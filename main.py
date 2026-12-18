#!/usr/bin/env python3
"""
QUALTERM. Qualterm makes investing simple. Get stock analysis, custom KPIs, valuation metrics, filings, and decades of price history in your terminal.

Palette (Bloomberg-like, NOT all amber):
  black #000000 background, white #FFFFFF primary text,
  orange #FFA500 sparingly (section titles, security-header price,
  active tab, news headlines),
  green #00C000 up, red #FF3333 down, blue #5B8DEF active tab / links,
  thin dark-gray #333333 borders.
Command line pinned to the top, status bar at the bottom with clock and
US market-open status (NYSE hours 9:30-16:00 Mon-Fri US/Eastern,
holiday-agnostic - labelled as such in the status bar).

Charts are REAL matplotlib charts (candles, volume, SMA overlays for GP;
revenue / net income / EPS / margins for GF; one small chart per
company-specific KPI for KPI), rendered to PNG and shown in the TUI
with textual-image half-cells. There is no ASCII chart anywhere: if
the image widget cannot render, the PNG path is printed and the chart
can be opened from disk.

The top of the screen pins an active-ticker header (price, $ and %
change, refreshed every 5s) once any ticker command has run; it stays
put no matter which command runs next. DES is the Bloomberg DES screen:
security header, description, company information, market data, Nasdaq
short interest + FINRA daily short volume.

Data, free only:
  - Stocks: yfinance direct, Yahoo chart API fallback.
  - Macro: FRED, key optional via env var FRED_API_KEY.
  - Filings: SEC EDGAR (data.sec.gov). Set SEC_CONTACT_EMAIL to your own
    contact address; it is sent in the User-Agent to SEC, FRED and FINRA.
    The placeholder default (you@example.com) may be rejected by SEC.
  - Crypto: Binance via ccxt when reachable (single-source rows), else
    yfinance BTC-USD/ETH-USD.

Run:  .venv/bin/python main.py
Serve: .venv/bin/textual serve main.py   (or: textual serve "main.py")
  WARNING: textual serve has no app-level authentication. Anyone who can
  reach the served port gets full command access (outbound fetches on
  this host, file writes under screenshots/ and kpi_cache/). Never bind
  it beyond localhost or expose it through a tunnel.

Backtest rule (exact, see backtest_sma()):
  0.1% fees and 0.1% slippage per side (0.2% per position change),
  signal on close t, fill at open t+1 (the overnight gap from the
  signal close to the fill open is not earned), last 30% of the
  evaluated sample held out for out-of-sample testing only.
  In-sample and out-of-sample are reported separately, rule vs buy & hold,
  with CAGR, max drawdown and Sharpe for each.

Technicals shown on GP are only the ones Anurag actually uses
(SMA 20/50/200, RSI-14, MACD daily+weekly, Bollinger %B, Williams %R
and CCI as oversold context only, distance from 52-week high,
1M/3M returns, relative volume, ATR(14) as % of price). Every indicator
carries a one-line why it matters. No indicator is added for decoration.
"""

from __future__ import annotations

import asyncio
import contextvars
import datetime as _dt
import html as _html
import json
import math
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from zoneinfo import ZoneInfo

import matplotlib

matplotlib.use("Agg")  # before any pyplot import anywhere (headless-safe)
import pandas as pd
from rich.text import Text
from textual.app import App

try:
    import yfinance as yf
except Exception:  # pragma: no cover - yfinance is a hard requirement
    yf = None

try:
    from textual_image.widget import HalfcellImage
    from textual_image.widget import Image as _AutoImage

    # Full-resolution graphics only when the terminal itself reported
    # Sixel/TGP support in textual-image's probe (cached at import,
    # before Textual owns stdin). The auto widget alone is NOT safe:
    # with stdout not a TTY (textual serve, headless pilot) it falls
    # back to unicode blocks, so those paths keep HalfcellImage.
    # BBG_CHART_IMAGE=halfcell forces half-cells; =auto forces the
    # auto widget (only sensible on a graphics-capable TTY).
    _chart_env = os.environ.get("BBG_CHART_IMAGE", "").strip().lower()
    CHART_PROBE_ERROR = ""
    if _chart_env == "auto":
        ChartImage = _AutoImage
        CHART_RENDER_MODE = "auto (forced)"
    elif _chart_env == "halfcell":
        ChartImage = HalfcellImage
        CHART_RENDER_MODE = "halfcell (forced)"
    else:
        ChartImage = HalfcellImage
        CHART_RENDER_MODE = "halfcell"
        if sys.__stdout__ is not None and sys.__stdout__.isatty():
            try:
                from textual_image._terminal import probe_terminal

                _caps = probe_terminal()
                if _caps.sixel or _caps.tgp:
                    ChartImage = _AutoImage
                    CHART_RENDER_MODE = "sixel" if _caps.sixel else "tgp"
            except Exception as _probe_e:
                # Never swallow: surfaced in status bar and mount log.
                CHART_PROBE_ERROR = f"{type(_probe_e).__name__}: {_probe_e}"
except Exception:  # pragma: no cover - chart PNG still saved + path printed
    HalfcellImage = None
    ChartImage = None
    CHART_RENDER_MODE = "none"
    CHART_PROBE_ERROR = "textual-image import failed"

# ---------------------------------------------------------------- palette
BLACK = "#000000"
WHITE = "#FFFFFF"
YELLOW = "#FFA500"  # accent orange (was yellow)
ORANGE = "#FFA500"
GREEN = "#00C000"
RED = "#FF3333"
BLUE = "#5B8DEF"
GRAY = "#333333"
MUTED = "#AAAAAA"

DEFAULT_TICKER = "NVDA"
SCREENSHOTS_DIR = Path(__file__).resolve().parent / "screenshots"
_SESSION_ID = uuid.uuid4().hex[:8]

# ---------------------------------------------------------------- data layer


def _contact_email() -> str:
    return os.environ.get("SEC_CONTACT_EMAIL", "").strip() or "you@example.com"


def _sec_ua() -> str:
    """Honest User-Agent with the operator's own contact address.
    Set SEC_CONTACT_EMAIL; the placeholder may be rejected by SEC."""
    return f"Qualterm/0.4 (contact: {_contact_email()})"


SEC_UA = _sec_ua()  # snapshot for compatibility; prefer _sec_ua()
HONEST_UA = SEC_UA


def _edgar_headers(host: str | None = None) -> dict:
    h = {"User-Agent": _sec_ua(), "Accept": "application/json"}
    if host:
        h["Host"] = host
    return h


EDGAR_HEADERS = _edgar_headers("data.sec.gov")

# Ticker whitelist: checked before any filesystem path or URL is built
# from user input (path traversal / URL injection guard).
_TICKER_RE = re.compile(r"[A-Z0-9][A-Z0-9.\-]{0,14}")


def _valid_ticker(ticker) -> bool:
    return isinstance(ticker, str) and _TICKER_RE.fullmatch(ticker.upper()) is not None


def _normalize_ticker(ticker: str, sink: str) -> str:
    """Per-sink share-class form: Yahoo uses BRK-B, SEC/Nasdaq/FINRA
    use BRK.B. Index/future/FX symbols (^GSPC, ES=F, EURUSD=X) pass
    through unchanged for Yahoo."""
    t = str(ticker).upper().strip()
    if sink == "yahoo":
        if t.startswith("^") or "=" in t:
            return t
        return t.replace(".", "-")
    if sink in ("sec", "nasdaq", "finra"):
        return t.replace("-", ".")
    return t


def _fnum(x):
    """float(x) if finite, else None. Guards untyped yfinance values."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


# Bounded, status-checked HTTP reads (no unbounded r.read() anywhere).
_MAX_JSON_BYTES = 50 * 1024 * 1024
_MAX_HTML_BYTES = 30 * 1024 * 1024
_MAX_TEXT_BYTES = 10 * 1024 * 1024


def _read_capped(resp, max_bytes: int) -> bytes:
    status = getattr(resp, "status", 200)
    if status != 200:
        raise urllib.error.HTTPError(getattr(resp, "url", ""), status, "non-200", None, None)
    data = resp.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(f"response exceeds {max_bytes} byte cap")
    return data


def _fetch_bytes(url, headers=None, timeout=20, max_bytes=_MAX_TEXT_BYTES) -> bytes:
    req = urllib.request.Request(url, headers=headers or {"User-Agent": _sec_ua()})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return _read_capped(r, max_bytes)


def _fetch_json(url, headers=None, timeout=20, max_bytes=_MAX_JSON_BYTES):
    return json.loads(_fetch_bytes(url, headers, timeout, max_bytes).decode("utf-8", "ignore"))


# SEC fair-access throttling: serialize SEC requests, minimum interval,
# bounded backoff on 429/503. A 429 after retries raises, and callers
# mark the result partial instead of caching it as complete.
_SEC_LOCK = threading.Lock()
_SEC_LAST = [0.0]
_SEC_MIN_INTERVAL = 0.12


def _sec_fetch_bytes(url, timeout=30, max_bytes=_MAX_HTML_BYTES) -> bytes:
    host = urllib.parse.urlparse(url).hostname
    headers = _edgar_headers(host if host == "data.sec.gov" else None)
    delay = 1.0
    for attempt in range(4):
        with _SEC_LOCK:
            wait = _SEC_MIN_INTERVAL - (time.monotonic() - _SEC_LAST[0])
            if wait > 0:
                time.sleep(wait)
            _SEC_LAST[0] = time.monotonic()
        try:
            return _fetch_bytes(url, headers, timeout, max_bytes)
        except urllib.error.HTTPError as e:
            if e.code in (429, 503) and attempt < 3:
                retry_after = _fnum((e.headers or {}).get("Retry-After")) if e.headers else None
                time.sleep(min(retry_after or delay, 30.0))
                delay *= 2
                continue
            raise
    raise RuntimeError("SEC request failed after retries")  # pragma: no cover


def _sec_fetch_json(url, timeout=30):
    return json.loads(_sec_fetch_bytes(url, timeout, _MAX_JSON_BYTES).decode("utf-8", "ignore"))


def _atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{_SESSION_ID}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(json.dumps(payload))
    os.replace(tmp, path)


# v4: generic KPI fallback no longer serves yfinance Normalized
# EBITDA (NFLX showed $30.25B on $45.18B revenue); EBITDA is now
# computed from SEC operating income + D&A. Older caches would
# serve the wrong series for up to 24h.
# v5: KPI series may carry a vintage-change footnote note.
# v6: UBER fundamentals may carry an insurance_reserve_build series
# (extension XBRL, deducted in adj FCF) and NOW KPI may carry an
# SBC % of revenue series. Older caches lack both and would serve
# the overstated UBER adj FCF yield for up to 24h.
_CACHE_SCHEMA = 6
_NEGATIVE_TTL_SECONDS = 300


def _load_cache(path: Path, ticker: str, ttl: float, validate):
    """Validated cache read: schema version, ticker match, sane
    timestamp (future timestamps rejected), TTL (short negative TTL
    for partial results), and payload shape. Returns data or None."""
    try:
        cached = json.loads(path.read_text())
        if not isinstance(cached, dict) or cached.get("schema") != _CACHE_SCHEMA:
            return None
        if cached.get("ticker") != ticker:
            return None
        fetched_at = _fnum(cached.get("fetched_at"))
        if fetched_at is None:
            return None
        age = time.time() - fetched_at
        if age < -60:  # future timestamp: never fresh
            return None
        stored_ttl = _fnum(cached.get("ttl_seconds")) or ttl
        if age >= min(ttl, stored_ttl):
            return None
        data = cached.get("data")
        return data if validate(data) else None
    except Exception:
        return None


def _save_cache(path: Path, ticker: str, data: dict, complete: bool, ttl: float) -> None:
    try:
        _atomic_write_json(
            path,
            {
                "schema": _CACHE_SCHEMA,
                "ticker": ticker,
                "fetched_at": time.time(),
                "ttl_seconds": ttl if complete else _NEGATIVE_TTL_SECONDS,
                "complete": complete,
                "data": data,
            },
        )
    except Exception:
        pass


def _unique_png(ticker: str, kind: str) -> Path:
    """Unique screenshot filename per render (concurrent sessions /
    commands never overwrite each other's chart)."""
    safe = re.sub(r"[^A-Za-z0-9.\-]", "_", ticker.lower())
    return SCREENSHOTS_DIR / f"{safe}-{kind}-{_SESSION_ID}-{uuid.uuid4().hex[:6]}.png"


_RENDER_LOCK = threading.Lock()


def _render_locked(fn):
    """Serialize matplotlib renders (pyplot global state) and always
    close figures, including on render failure."""
    import functools

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with _RENDER_LOCK:
            try:
                return fn(*args, **kwargs)
            finally:
                try:
                    import matplotlib.pyplot as plt

                    plt.close("all")
                except Exception:
                    pass

    return wrapper


def _yf_history(ticker: str, period: str = "1y", interval: str = "1d") -> pd.DataFrame:
    """Daily history via yfinance, Yahoo chart API fallback.

    Returns a DataFrame with a DatetimeIndex and columns
    Open/High/Low/Close/Volume (plus Adj Close when the source provides
    it), or an empty DataFrame on failure. The source actually used is
    attached as df.attrs['source']. Unknown period/interval fails
    loudly (empty frame, source says why) instead of silently
    substituting a different range or granularity.
    """
    periods = {"5d", "1mo", "3mo", "6mo", "1y", "2y", "3y", "5y", "10y", "max"}
    intervals = {"1d", "1wk", "1mo"}
    if period not in periods or interval not in intervals:
        df = pd.DataFrame()
        df.attrs["source"] = f"none (unsupported period={period!r} interval={interval!r})"
        return df
    sym = _normalize_ticker(ticker, "yahoo")
    if yf is not None:
        try:
            df = yf.Ticker(sym).history(period=period, interval=interval, auto_adjust=False)
            if df is not None and not df.empty and "Close" in df.columns:
                df.attrs["source"] = "yfinance"
                return df
        except Exception:
            pass
    # Fallback: Yahoo chart API directly (same data as yfinance, no crumb
    # dance). Stooq was tried first on this VM and is blocked by a
    # JavaScript browser-verification challenge, so it is not used.
    # Honest User-Agent (no browser spoofing).
    try:
        qsym = urllib.parse.quote(sym, safe="")
        url = (
            f"https://query2.finance.yahoo.com/v8/finance/chart/{qsym}"
            f"?range={period}&interval={interval}"
        )
        payload = _fetch_json(url, {"User-Agent": _sec_ua()}, timeout=25, max_bytes=_MAX_JSON_BYTES)
        result = payload["chart"]["result"][0]
        ts = result["timestamp"]
        q = result["indicators"]["quote"][0]
        idx = pd.to_datetime(ts, unit="s", utc=True).tz_convert("America/New_York")
        cols = {
            "Open": q["open"],
            "High": q["high"],
            "Low": q["low"],
            "Close": q["close"],
            "Volume": q["volume"],
        }
        adj = (result["indicators"].get("adjclose") or [{}])[0].get("adjclose")
        if adj is not None and len(adj) == len(ts):
            cols["Adj Close"] = adj
        df = pd.DataFrame(cols, index=idx)
        df.index.name = "Date"
        df = df.dropna(subset=["Close"])
        if not df.empty:
            df.attrs["source"] = "yahoo chart API (yfinance failed)"
            return df
    except Exception:
        pass
    df = pd.DataFrame()
    df.attrs["source"] = "none (yfinance + yahoo chart API both failed)"
    return df


def _quote(ticker: str):
    """(price, prev_close, change_pct, source). A single valid bar
    returns its price with prev/chg None. Non-finite or zero previous
    closes never propagate into a change figure."""
    df = _yf_history(ticker, period="5d")
    src = df.attrs.get("source", "none")
    if df.empty or "Close" not in df.columns:
        return None, None, None, src
    close = pd.to_numeric(df["Close"], errors="coerce").dropna()
    close = close[close.apply(lambda v: math.isfinite(float(v)) and float(v) > 0)]
    if close.empty:
        return None, None, None, src
    price = float(close.iloc[-1])
    if len(close) < 2:
        return price, None, None, src
    prev = float(close.iloc[-2])
    if not math.isfinite(prev) or prev == 0:
        return price, None, None, src
    return price, prev, (price / prev - 1.0) * 100.0, src


WORLD_TICKERS = [
    ("S&P 500", "^GSPC"),
    ("Dow", "^DJI"),
    ("Nasdaq", "^IXIC"),
    ("Russell 2000", "^RUT"),
    ("S&P 500 Fut", "ES=F"),
    ("Nasdaq Fut", "NQ=F"),
    ("EUR/USD", "EURUSD=X"),
    ("GBP/USD", "GBPUSD=X"),
    ("USD/JPY", "USDJPY=X"),
    ("US 10Y Yield", "^TNX"),
    ("BTC/USD", "BTC-USD"),
    ("ETH/USD", "ETH-USD"),
]


_CCXT_STATE = {"failures": 0, "retry_after": 0.0}


def fetch_world() -> list[dict]:
    """One row per WORLD ticker. Each row is single-source: crypto
    price and % change both come from ccxt/Binance (USDT) when it
    answers, otherwise both from yfinance (USD). Sources are never
    mixed inside a row. ccxt failures back off exponentially instead
    of retrying every refresh forever."""
    crypto = {}
    if time.monotonic() >= _CCXT_STATE["retry_after"]:
        try:
            import ccxt

            ex = ccxt.binance({"enableRateLimit": True, "timeout": 5000})
            for sym in ("BTC/USDT", "ETH/USDT"):
                t = ex.fetch_ticker(sym)
                last, pct = _fnum(t.get("last")), _fnum(t.get("percentage"))
                if last is None:
                    raise ValueError("ccxt ticker missing last price")
                if pct is None:
                    open_ = _fnum(t.get("open"))
                    pct = (last / open_ - 1.0) * 100.0 if open_ else None
                crypto[sym] = (last, pct)
            _CCXT_STATE["failures"] = 0
            _CCXT_STATE["retry_after"] = 0.0
        except Exception:
            crypto = {}
            _CCXT_STATE["failures"] += 1
            backoff = min(60 * (2 ** _CCXT_STATE["failures"]), 1800)
            _CCXT_STATE["retry_after"] = time.monotonic() + backoff
    rows = []
    for name, sym in WORLD_TICKERS:
        ccxt_sym = {"BTC-USD": "BTC/USDT", "ETH-USD": "ETH/USDT"}.get(sym)
        if ccxt_sym and ccxt_sym in crypto:
            price, chg = crypto[ccxt_sym]
            rows.append(
                {
                    "name": name,
                    "symbol": sym,
                    "price": price,
                    "chg_pct": chg,
                    "source": "ccxt/binance (USDT)",
                }
            )
            continue
        price, _prev, chg, src = _quote(sym)
        rows.append({"name": name, "symbol": sym, "price": price, "chg_pct": chg, "source": src})
    return rows


def _parse_pubdate(value):
    """Parse a yfinance pubDate/displayTime into an ET-aware datetime."""
    if not value:
        return None
    try:
        dt = pd.to_datetime(value, utc=True)
        return dt.tz_convert("America/New_York")
    except Exception:
        return None


def fetch_news(ticker: str) -> tuple[list[dict], str]:
    """Latest headlines for a ticker. yfinance first, EDGAR filings fallback.

    Returns (items, source_label). Items are dicts with title/publisher/
    link/pub (ET datetime or None) and date_only for filing rows (SEC
    filing dates carry no time; none is invented). Never invents
    headlines: empty list means 'No headlines returned'.
    """
    if yf is not None:
        try:
            raw = yf.Ticker(_normalize_ticker(ticker, "yahoo")).news or []
            items = []
            for n in raw:
                c = n.get("content", n) if isinstance(n, dict) else {}
                title = c.get("title") or n.get("title")
                if not title:
                    continue
                items.append(
                    {
                        "title": title,
                        "publisher": (c.get("provider", {}) or {}).get("displayName")
                        or n.get("publisher")
                        or "",
                        "link": (c.get("canonicalUrl", {}) or {}).get("url")
                        or (c.get("clickThroughUrl", {}) or {}).get("url")
                        or "",
                        "pub": _parse_pubdate(c.get("pubDate") or c.get("displayTime")),
                        "kind": "news",
                        "date_only": False,
                    }
                )
            if items:
                return items[:15], "yfinance"
        except Exception:
            pass
    try:
        cik = _ticker_to_cik(ticker)
        if cik:
            data = _sec_fetch_json(f"https://data.sec.gov/submissions/CIK{cik}.json", timeout=20)
            recent = data.get("filings", {}).get("recent", {})
            items = []
            for form, date, acc in zip(
                recent.get("form", []),
                recent.get("filingDate", []),
                recent.get("accessionNumber", []),
            ):
                try:
                    fdate = _dt.date.fromisoformat(str(date)[:10])
                except ValueError:
                    continue
                acc_q = urllib.parse.quote(str(acc).replace("-", ""), safe="")
                items.append(
                    {
                        "title": f"{form} filed {fdate.isoformat()}",
                        "publisher": "SEC EDGAR",
                        "link": f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc_q}/",
                        # Noon ET on the filing date: ordering only,
                        # rendered date-only, no invented time.
                        "pub": _dt.datetime.combine(
                            fdate, _dt.time(12, 0), tzinfo=ZoneInfo("America/New_York")
                        ),
                        "kind": "filing",
                        "date_only": True,
                    }
                )
                if len(items) >= 15:
                    break
            if items:
                return items, "SEC EDGAR filings (no yfinance news returned)"
    except Exception:
        pass
    return [], "yfinance (none returned) / EDGAR (none returned)"


_CIK_CACHE: dict[str, str] = {}  # successes only; failures never cached
_CIK_MAP: dict[str, str] | None = None
_CIK_ALIASES = {"GOOGL": "GOOG"}


def _ticker_to_cik(ticker: str):
    """Resolve a ticker to a 10-digit CIK via SEC's company_tickers.json.
    Share-class separators are normalized (BRK.B / BRK-B / BRKB all
    match), GOOGL aliases to GOOG, and failures are not cached (a
    transient failure must not poison the process, or other sessions
    under textual serve, for its whole life)."""
    global _CIK_MAP
    key = _normalize_ticker(ticker, "sec")
    if key in _CIK_CACHE:
        return _CIK_CACHE[key]
    try:
        if _CIK_MAP is None:
            data = _sec_fetch_json("https://www.sec.gov/files/company_tickers.json", timeout=20)
            mapping: dict[str, str] = {}
            for v in data.values():
                t = str(v.get("ticker", "")).upper()
                cik = str(v["cik_str"]).zfill(10)
                mapping.setdefault(t, cik)
                mapping.setdefault(re.sub(r"[.\-/]", "", t), cik)
            _CIK_MAP = mapping
        cik = (
            _CIK_MAP.get(key)
            or _CIK_MAP.get(re.sub(r"[.\-/]", "", key))
            or _CIK_MAP.get(_CIK_ALIASES.get(key, ""))
        )
    except Exception:
        return None
    if cik:
        _CIK_CACHE[key] = cik
    return cik


def fetch_description(ticker: str) -> dict:
    """Company description + key facts via yfinance info."""
    info = {}
    if yf is not None:
        try:
            info = yf.Ticker(_normalize_ticker(ticker, "yahoo")).info or {}
        except Exception:
            info = {}
    return info if isinstance(info, dict) else {}


def fetch_financials(ticker: str) -> dict:
    """Annual + quarterly financials via yfinance. The source label is
    set from the actual outcome, never claimed before the fetch."""
    out = {
        "source": "none (yfinance unavailable)",
        "income": None,
        "balance": None,
        "cashflow": None,
        "quarterly_income": None,
    }
    if yf is not None:
        try:
            t = yf.Ticker(_normalize_ticker(ticker, "yahoo"))
            out["income"] = t.financials
            out["balance"] = t.balance_sheet
            out["cashflow"] = t.cashflow
            out["quarterly_income"] = t.quarterly_financials
            got = any(
                f is not None and not (hasattr(f, "empty") and f.empty)
                for f in (out["income"], out["balance"], out["cashflow"], out["quarterly_income"])
            )
            out["source"] = "yfinance" if got else "yfinance (no financials returned)"
        except Exception:
            out["source"] = "none (yfinance fetch failed)"
    return out


def fetch_recommendations(ticker: str):
    """Analyst recommendation counts by period via yfinance, or None."""
    if yf is None:
        return None
    try:
        rec = yf.Ticker(_normalize_ticker(ticker, "yahoo")).recommendations
        if rec is None or rec.empty:
            return None
        return rec
    except Exception:
        return None


def fetch_eco() -> tuple[str, list[str]]:
    """Economic calendar. FRED releases/dates if FRED_API_KEY is set,
    otherwise a plain statement that the key is required (no invented
    events). Returns (source_label, lines). Dates are filtered to the
    next 30 days (ET) and sorted here, whatever the API returns; an
    unexpected response shape is reported as such, never rendered as
    'no releases'. The API key is URL-encoded and never echoed."""
    key = os.environ.get("FRED_API_KEY", "").strip()
    if not key:
        return (
            "FRED (no key)",
            [
                "FRED_API_KEY is not set.",
                "Set it to load the FRED releases calendar:",
                "  export FRED_API_KEY=<your key>",
                "No events are shown rather than invented ones.",
            ],
        )
    today = _dt.datetime.now(ZoneInfo("America/New_York")).date()
    end = today + _dt.timedelta(days=30)
    params = urllib.parse.urlencode(
        {
            "api_key": key,
            "file_type": "json",
            "realtime_start": today.isoformat(),
            "realtime_end": end.isoformat(),
            "sort_order": "asc",
            "limit": "1000",
        }
    )
    try:
        data = _fetch_json(
            f"https://api.stlouisfed.org/fred/releases/dates?{params}",
            {"User-Agent": _sec_ua()},
            timeout=20,
            max_bytes=_MAX_JSON_BYTES,
        )
    except Exception:
        return ("FRED (error)", ["FRED request failed (details withheld; check key/network)."])
    rows = data.get("release_dates") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return ("FRED (unexpected shape)", ["FRED response had no release_dates list."])
    dated = []
    for d in rows:
        if not isinstance(d, dict):
            continue
        try:
            day = _dt.date.fromisoformat(str(d.get("date"))[:10])
        except ValueError:
            continue
        if today <= day <= end:
            dated.append((day, str(d.get("release_name", ""))))
    dated.sort()
    lines = [f"{day.isoformat()}  {name}" for day, name in dated[:20]]
    return ("FRED releases/dates", lines or ["No releases in the next 30 days."])


# ---------------------------------------------------------------- short data
# DES short interest + short volume. Both sources verified working from
# this VM on Dec 10, 2026. Never invented: a failed source renders its
# block as unavailable, never a stale or guessed number.

# Nasdaq's unofficial API rejects honest User-Agents, so a browser UA
# is kept here only. Reliability/ToS risk: a 403/429 or shape change
# breaks DES short interest (yfinance fallback then applies).
NASDAQ_SI_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36",
    "Accept": "application/json",
}


def _parse_int(s):
    """int from '1,234', '1,234.0', 1234; None for 'N/A' etc."""
    if s is None:
        return None
    v = _fnum(str(s).replace(",", "").strip())
    return int(v) if v is not None else None


def fetch_short_interest(ticker: str):
    """Nasdaq short interest: twice-monthly settlements, lags ~2 weeks.
    Returns {'latest': {...}, 'prior': {...}, 'source': 'Nasdaq'} or
    None. Rows are sorted by parsed settlement date (newest first)
    here, never assumed to arrive in order. Never presented as live."""
    try:
        sym = urllib.parse.quote(_normalize_ticker(ticker, "nasdaq"), safe="")
        data = _fetch_json(
            f"https://api.nasdaq.com/api/quote/{sym}/short-interest",
            NASDAQ_SI_HEADERS,
            timeout=20,
            max_bytes=_MAX_JSON_BYTES,
        )
        rows = data.get("data", {}).get("shortInterestTable", {}).get("rows", [])
        if not isinstance(rows, list) or not rows:
            return None

        def _row(d):
            raw_date = str(d.get("settlementDate", ""))
            parsed = None
            for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%m-%d-%Y"):
                try:
                    parsed = _dt.datetime.strptime(raw_date, fmt).date()
                    break
                except ValueError:
                    continue
            return {
                "settlement_date": parsed.isoformat() if parsed else raw_date,
                "_parsed": parsed,
                "interest": _parse_int(d.get("interest")),
                "avg_daily_volume": _parse_int(d.get("avgDailyShareVolume")),
                "days_to_cover": _fnum(d.get("daysToCover")),
            }

        parsed_rows = [_row(d) for d in rows if isinstance(d, dict)]
        parsed_rows = [r for r in parsed_rows if r["interest"] is not None]
        if not parsed_rows:
            return None
        parsed_rows.sort(key=lambda r: r["_parsed"] or _dt.date.min, reverse=True)
        for r in parsed_rows:
            r.pop("_parsed", None)
        latest = parsed_rows[0]
        prior = parsed_rows[1] if len(parsed_rows) > 1 else None
        return {"latest": latest, "prior": prior, "source": "Nasdaq"}
    except Exception:
        return None


def fetch_short_volume(ticker: str, max_days_back: int = 10):
    """FINRA daily short sale volume (CNMS file), 1-day-lag flow data:
    shares shorted that day, NOT the outstanding short position.
    Walks back up to max_days_back calendar days (long holiday +
    publication lag). A malformed matching row continues the walk to
    older files instead of giving up. Zero total volume yields
    short_pct=None (n/a), never an invented 0.0%.
    Returns {'file_date', 'short_volume', 'short_exempt_volume',
    'total_volume', 'short_pct', 'source': 'FINRA'} or None."""
    forms = {
        _normalize_ticker(ticker, "finra"),
        ticker.upper().replace(".", "/"),
        ticker.upper().replace(".", "-"),
        ticker.upper(),
    }
    today = _dt.datetime.now(ZoneInfo("America/New_York")).date()
    for back in range(max_days_back + 1):
        day = today - _dt.timedelta(days=back)
        datestr = day.strftime("%Y%m%d")
        url = f"https://cdn.finra.org/equity/regsho/daily/CNMSshvol{datestr}.txt"
        try:
            text = _fetch_bytes(
                url, {"User-Agent": _sec_ua()}, timeout=30, max_bytes=_MAX_TEXT_BYTES
            ).decode("utf-8", "ignore")
        except Exception:
            continue
        for line in text.splitlines():
            parts = line.split("|")
            if len(parts) < 5 or parts[1].upper() not in forms:
                continue  # header/trailer/other symbols
            short_vol = _fnum(parts[2])
            short_exempt = _fnum(parts[3])
            total_vol = _fnum(parts[4])
            if short_vol is None or total_vol is None:
                break  # malformed matching row: try an older file
            return {
                "file_date": day,
                "short_volume": short_vol,
                "short_exempt_volume": short_exempt if short_exempt is not None else 0.0,
                "total_volume": total_vol,
                "short_pct": (short_vol / total_vol * 100.0) if total_vol else None,
                "source": "FINRA",
            }
    return None


_SEC_INFO_CACHE: dict[str, dict] = {}


def _sec_company_info(ticker: str) -> dict:
    """SEC submissions header facts (fiscalYearEnd, sic,
    sicDescription), successes cached, failures not. {} on failure."""
    key = _normalize_ticker(ticker, "sec")
    if key in _SEC_INFO_CACHE:
        return _SEC_INFO_CACHE[key]
    cik = _ticker_to_cik(ticker)
    if not cik:
        return {}
    try:
        data = _sec_fetch_json(f"https://data.sec.gov/submissions/CIK{cik}.json", timeout=20)
    except Exception:
        return {}
    info = {
        "fiscal_year_end": str(data.get("fiscalYearEnd", "")),
        "sic": str(data.get("sic", "")),
        "sic_description": str(data.get("sicDescription", "")),
    }
    _SEC_INFO_CACHE[key] = info
    return info


def _fiscal_year_end(ticker: str):
    """Fiscal year end (e.g. '~January 25') from SEC submissions, or
    None. Validated as a real calendar date; labelled approximate
    because 52/53-week fiscal years float around the nominal date."""
    fye = _sec_company_info(ticker).get("fiscal_year_end", "")
    if len(fye) == 4 and fye.isdigit():
        mm, dd = int(fye[:2]), int(fye[2:])
        try:
            real = _dt.date(2024, mm, dd)  # leap year: Feb 29 is real
        except ValueError:
            return None
        return f"~{real.strftime('%B')} {dd} (52/53-week years may shift)"
    return None


# ---------------------------------------------------------------- technicals
# Only the indicators Anurag actually uses. Each one carries a one-line
# why it matters; nothing is added for decoration.


def _ema(s: pd.Series, span: int) -> pd.Series:
    return s.ewm(span=span, adjust=False).mean()


def _rsi(close: pd.Series, n: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / n, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / n, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, float("nan"))
    rsi = 100 - (100 / (1 + rs))
    # No losses at all is maximum overbought (RSI 100), not NaN; a
    # perfectly flat series is neutral 50.
    rsi = rsi.mask((avg_loss == 0) & (avg_gain > 0), 100.0)
    rsi = rsi.mask((avg_loss == 0) & (avg_gain == 0), 50.0)
    return rsi


def _atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    high, low, close = df["High"], df["Low"], df["Close"]
    prev_close = close.shift(1)
    tr = pd.concat([high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(
        axis=1
    )
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def _cci(df: pd.DataFrame, n: int = 20) -> pd.Series:
    tp = (df["High"] + df["Low"] + df["Close"]) / 3
    sma = tp.rolling(n).mean()
    md = tp.rolling(n).apply(lambda x: float(pd.Series(x).sub(pd.Series(x).mean()).abs().mean()))
    return (tp - sma) / (0.015 * md.replace(0, float("nan")))


def _williams_r(df: pd.DataFrame, n: int = 14) -> pd.Series:
    hh = df["High"].rolling(n).max()
    ll = df["Low"].rolling(n).min()
    return (hh - df["Close"]) / (hh - ll).replace(0, float("nan")) * -100


def _macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9):
    line = _ema(close, fast) - _ema(close, slow)
    sig = _ema(line, signal)
    return line, sig, line - sig


def compute_technicals(df: pd.DataFrame) -> dict:
    """Technicals Anurag uses, from daily bars (GP fetches 5y so the
    weekly MACD and 52-week high have real history). Every input is
    sliced to the last valid-close date, so all lines describe the
    same session. Values are floats or None when history is short.
    Cross events are reported only within the last 20 sessions."""
    out = {"error": None}
    close_all = pd.to_numeric(df["Close"], errors="coerce").dropna()
    close_all = close_all[close_all > 0]
    if len(close_all) < 50:
        out["error"] = f"Not enough history ({len(close_all)} bars) for technicals."
        return out
    last_date = close_all.index[-1]
    d = df.loc[:last_date].copy()
    for col in ("Open", "High", "Low", "Close", "Volume"):
        if col in d.columns:
            d[col] = pd.to_numeric(d[col], errors="coerce")
    close = d["Close"].dropna()
    close = close[close > 0]
    price = float(close.iloc[-1])
    out["price"] = price
    out["last_date"] = last_date
    out["bars"] = len(close)

    sma = {}
    for n in (20, 50, 200):
        s_ = close.rolling(n).mean()
        sma[n] = float(s_.iloc[-1]) if len(close) >= n and pd.notna(s_.iloc[-1]) else None
    out["sma"] = sma
    out["above_sma"] = {n: (price > v) if v is not None else None for n, v in sma.items()}

    out["cross"] = None
    out["sma50_above_200"] = None
    out["dist_sma200_pct"] = None
    if sma[50] is not None and sma[200] is not None:
        diff = (close.rolling(50).mean() - close.rolling(200).mean()).dropna()
        out["sma50_above_200"] = bool(diff.iloc[-1] > 0)
        signs = (diff > 0).astype(int)
        flips = signs[signs.diff().fillna(0) != 0]
        if len(flips):
            last_flip_idx = flips.index[-1]
            pos = len(diff) - 1 - diff.index.get_loc(last_flip_idx)
            if pos < 20:  # flip day + today inside a 20-session window
                out["cross"] = {
                    "type": "golden" if bool(diff.iloc[-1] > 0) else "death",
                    "sessions_ago": int(pos),
                    "date": str(last_flip_idx.date()),
                }
        out["dist_sma200_pct"] = (price / sma[200] - 1) * 100

    rsi = _rsi(close)
    out["rsi14"] = float(rsi.iloc[-1]) if pd.notna(rsi.iloc[-1]) else None

    m_line, m_sig, m_hist = _macd(close)
    out["macd"] = (
        (float(m_line.iloc[-1]), float(m_sig.iloc[-1]), float(m_hist.iloc[-1]))
        if pd.notna(m_hist.iloc[-1])
        else None
    )
    # Weekly MACD from completed Friday weeks only: the in-progress
    # week (bin Friday not yet reached) is dropped, not labelled as a
    # weekly close. Needs >=104 weekly bars so EMA26/9 seed bias is
    # small; GP's 5y fetch normally provides ~260.
    weekly = close.resample("W-FRI").last().dropna()
    today = _dt.datetime.now(ZoneInfo("America/New_York")).date()
    if (
        len(weekly)
        and weekly.index[-1].date() >= today
        and last_date.date() < weekly.index[-1].date()
    ):
        weekly = weekly.iloc[:-1]
        out["macd_weekly_partial_excluded"] = True
    out["macd_weekly"] = None
    out["macd_weekly_bars"] = len(weekly)
    if len(weekly) >= 104:
        w_line, w_sig, w_hist = _macd(weekly)
        if pd.notna(w_hist.iloc[-1]):
            out["macd_weekly"] = (
                float(w_line.iloc[-1]),
                float(w_sig.iloc[-1]),
                float(w_hist.iloc[-1]),
            )

    # Bollinger convention: population std (ddof=0).
    mid = close.rolling(20).mean()
    sd = close.rolling(20).std(ddof=0)
    upper, lower = mid + 2 * sd, mid - 2 * sd
    if pd.notna(upper.iloc[-1]) and pd.notna(lower.iloc[-1]) and upper.iloc[-1] != lower.iloc[-1]:
        out["bollinger_pct_b"] = float(
            (price - float(lower.iloc[-1])) / (float(upper.iloc[-1]) - float(lower.iloc[-1]))
        )
        out["dist_lower_band_pct"] = (
            (price / float(lower.iloc[-1]) - 1) * 100 if float(lower.iloc[-1]) else None
        )
    else:
        out["bollinger_pct_b"] = None
        out["dist_lower_band_pct"] = None

    wr = _williams_r(d)
    out["williams_r"] = float(wr.iloc[-1]) if len(wr) and pd.notna(wr.iloc[-1]) else None
    cci = _cci(d)
    out["cci"] = float(cci.iloc[-1]) if len(cci) and pd.notna(cci.iloc[-1]) else None

    # 52-week high is the intraday High over the last 252 bars; with
    # fewer bars it is labelled by its actual bar count, not "52w".
    high = d["High"].dropna() if "High" in d.columns else close
    window = high.tail(252)
    out["high52"] = float(window.max()) if len(window) else None
    out["high52_bars"] = len(window)
    out["dist_52w_high_pct"] = (price / out["high52"] - 1) * 100 if out["high52"] else None

    def _ret(days):
        if len(close) > days and float(close.iloc[-1 - days]) > 0:
            return (price / float(close.iloc[-1 - days]) - 1) * 100
        return None

    out["ret_1m_pct"] = _ret(21)
    out["ret_3m_pct"] = _ret(63)

    out["rel_volume"] = None
    if "Volume" in d.columns:
        vol = d["Volume"]
        if len(vol) >= 21 and pd.notna(vol.iloc[-1]):
            denom = float(vol.iloc[-21:-1].mean())  # prior 20, excl. today
            if math.isfinite(denom) and denom > 0:
                out["rel_volume"] = float(vol.iloc[-1]) / denom

    atr = _atr(d)
    out["atr_pct"] = (
        float(atr.iloc[-1]) / price * 100 if len(atr) and pd.notna(atr.iloc[-1]) and price else None
    )
    return out


def _style_for(condition) -> str:
    """Green for bullish/above/positive, red for bearish/below/negative,
    white when neutral or unknown."""
    if condition is None:
        return WHITE
    return GREEN if condition else RED


def technicals_text(t: dict) -> Text:
    """Color-coded technicals strip. Each line: value + one-line why."""
    txt = Text()
    txt.append("TECHNICALS", style=f"bold {YELLOW}")
    txt.append("  (why each one matters, in one line)\n", style=MUTED)

    def line(label: str, value: str, style: str, why: str):
        txt.append(f"  {label:<16}", style=WHITE)
        txt.append(f"{value:<28}", style=style)
        txt.append(f"-- {why}\n", style=MUTED)

    sma = t["sma"]
    sma_vals = " / ".join(f"{sma[n]:,.2f}" if sma[n] is not None else "n/a" for n in (20, 50, 200))
    available = [n for n in (20, 50, 200) if t["above_sma"].get(n) is not None]
    above = [n for n in available if t["above_sma"].get(n)]
    below = [n for n in available if t["above_sma"].get(n) is False]
    # Trend judged on available SMAs only; green requires above every
    # available SMA (including SMA200 when it exists).
    if available and len(above) == len(available):
        trend = f"above all available SMAs {available}: uptrend intact"
        sma_style = GREEN
    elif available and len(below) == len(available):
        trend = f"below all available SMAs {available}: downtrend"
        sma_style = RED
    else:
        trend = f"above SMA{above} / below SMA{below}: mixed trend"
        sma_style = WHITE
    line(
        "SMA 20/50/200",
        sma_vals,
        sma_style,
        f"price {trend}; the trend filter for every trade idea",
    )

    if t.get("sma50_above_200") is not None:
        state = "SMA50 above SMA200" if t["sma50_above_200"] else "SMA50 below SMA200"
        cross = t.get("cross")
        if cross:
            ago = "today" if cross["sessions_ago"] == 0 else f"{cross['sessions_ago']} sessions ago"
            why = (
                f"{cross['type']} cross {ago} ({cross['date']}): the long-trend regime just flipped"
            )
        else:
            why = "no cross in the last 20 sessions: the long-trend regime is settled"
        line("50 vs 200", state, _style_for(t["sma50_above_200"]), why)
        if t.get("dist_sma200_pct") is not None:
            d = t["dist_sma200_pct"]
            line(
                "Dist to SMA200",
                f"{d:+.1f}%",
                _style_for(d > 0),
                "how stretched price is vs the long trend; far below = washed out",
            )

    if t.get("rsi14") is not None:
        r = t["rsi14"]
        style = YELLOW if r < 30 or r > 70 else WHITE
        tag = "oversold" if r < 30 else "overbought" if r > 70 else "neutral"
        line(
            "RSI(14)",
            f"{r:.1f} ({tag})",
            style,
            "momentum gauge; <30 oversold, >70 overbought, extremes mark turns",
        )

    if t.get("macd") is not None:
        m, s, h = t["macd"]
        line(
            "MACD daily",
            f"{m:+.2f} / sig {s:+.2f} (hist {h:+.2f})",
            _style_for(h > 0),
            "daily momentum: histogram >0 means momentum is building up",
        )
    if t.get("macd_weekly") is not None:
        m, s, h = t["macd_weekly"]
        partial = " (in-progress week excluded)" if t.get("macd_weekly_partial_excluded") else ""
        line(
            "MACD weekly",
            f"{m:+.2f} / sig {s:+.2f} (hist {h:+.2f})",
            _style_for(h > 0),
            f"weekly trend check, completed weeks only{partial}; daily signals only count if weekly agrees",
        )

    if t.get("bollinger_pct_b") is not None:
        b = t["bollinger_pct_b"]
        d = t["dist_lower_band_pct"]
        style = YELLOW if b < 0.2 or b > 0.8 else WHITE
        line(
            "Bollinger %B",
            f"{b:.2f}  ({d:+.1f}% vs lower band)",
            style,
            "%B near 0 = price riding the lower band, stretched down",
        )

    # Williams %R and CCI: oversold context only, shown only when oversold.
    wr, cci = t.get("williams_r"), t.get("cci")
    if wr is not None and wr < -80:
        line(
            "Williams %R",
            f"{wr:.0f} (oversold)",
            YELLOW,
            "short-term washout gauge; under -80 = sellers exhausted",
        )
    if cci is not None and cci < -100:
        line(
            "CCI(20)",
            f"{cci:.0f} (oversold)",
            YELLOW,
            "trend-exhaustion gauge; under -100 = stretched to the downside",
        )

    if t.get("dist_52w_high_pct") is not None:
        d = t["dist_52w_high_pct"]
        bars = t.get("high52_bars", 252)
        label = "52w high" if bars >= 252 else f"{bars}-bar high"
        line(
            label,
            f"{d:+.1f}% vs {t['high52']:,.2f}",
            _style_for(d > -10),
            "drawdown from the intraday high (green within 10%): how much has been given back",
        )
    r1, r3 = t.get("ret_1m_pct"), t.get("ret_3m_pct")
    if r1 is not None or r3 is not None:
        r1_s = f"{r1:+.1f}%" if r1 is not None else "n/a"
        r3_s = f"{r3:+.1f}%" if r3 is not None else "n/a"
        avail = [r for r in (r1, r3) if r is not None]
        ret_style = (
            GREEN if all(r > 0 for r in avail) else RED if all(r < 0 for r in avail) else WHITE
        )
        line(
            "1M / 3M return",
            f"{r1_s} / {r3_s}",
            ret_style,
            "short-term momentum: is the tape actually turning, or just bouncing",
        )
    if t.get("rel_volume") is not None:
        v = t["rel_volume"]
        line(
            "Rel volume",
            f"{v:.1f}x 20d avg",
            YELLOW if v > 1.5 else WHITE,
            "participation: a move on >1.5x volume is real, on thin volume it is noise",
        )
    if t.get("atr_pct") is not None:
        line(
            "ATR(14)",
            f"{t['atr_pct']:.1f}% of price",
            WHITE,
            "expected daily swing: size the position off this, not off vibes",
        )
    return txt


# ---------------------------------------------------------------- charts
# Real matplotlib charts. Candles are drawn by hand (no mplfinance on
# this VM). The PNG is saved at full resolution and shown in the TUI
# with textual-image half-cells; the PNG path is always printed so the
# full-res chart can be opened from disk.


def _mpl_style():
    """pyplot with the Bloomberg palette. Backend (Agg) is selected at
    module top, before any pyplot import."""
    import matplotlib.pyplot as plt

    plt.rcParams.update(
        {
            "figure.facecolor": "black",
            "axes.facecolor": "black",
            "axes.edgecolor": GRAY,
            "axes.labelcolor": WHITE,
            "text.color": WHITE,
            "xtick.color": WHITE,
            "ytick.color": WHITE,
            "grid.color": GRAY,
            "grid.alpha": 0.5,
            "font.family": "DejaVu Sans Mono",
        }
    )
    return plt


@_render_locked
def render_gp_chart(ticker: str, df: pd.DataFrame, out_path: Path, tui: bool = False) -> Path:
    """Candlestick chart: last 60 sessions, green/red candles with wicks,
    volume bars, SMA20/50/200 overlays, grid, dark background."""
    import matplotlib.pyplot as plt

    _mpl_style()
    d = df.tail(60).copy()
    close = df["Close"]
    sma20 = close.rolling(20).mean().tail(60)
    sma50 = close.rolling(50).mean().tail(60)
    sma200 = close.rolling(200).mean().tail(60)

    # tui=True renders the half-cell display variant: smaller figure
    # with much larger relative fonts, no baked title/legend (the
    # native caption above the chart carries those, always sharp).
    fig, (ax, axv) = plt.subplots(
        2,
        1,
        figsize=(13, 4.0) if tui else (14, 6.6),
        dpi=100,
        gridspec_kw={"height_ratios": [3, 1], "hspace": 0.08},
    )
    x = list(range(len(d)))
    width = 0.7
    for i, (_, r) in enumerate(d.iterrows()):
        up = r["Close"] >= r["Open"]
        color = GREEN if up else RED
        ax.plot([i, i], [r["Low"], r["High"]], color=color, linewidth=1.8 if tui else 1)
        ax.add_patch(
            plt.Rectangle(
                (i - width / 2, min(r["Open"], r["Close"])),
                width,
                max(abs(r["Close"] - r["Open"]), 0.001 * max(r["Close"], 1)),
                facecolor=color,
                edgecolor=color,
            )
        )
    _lw = 2.4 if tui else 1
    ax.plot(x, sma20.values, color=YELLOW, linewidth=_lw, label="SMA20")
    ax.plot(x, sma50.values, color=BLUE, linewidth=_lw, label="SMA50")
    ax.plot(x, sma200.values, color=ORANGE, linewidth=_lw, label="SMA200")
    src = df.attrs.get("source", "yfinance")
    if not tui:
        ax.set_title(
            f"{ticker}  --  daily candles {d.index[0].date()} to {d.index[-1].date()} "
            f"({len(d)} sessions) [{src}]",
            color=YELLOW,
            loc="left",
        )
        ax.legend(loc="upper left", facecolor="black", edgecolor=GRAY, labelcolor=WHITE)
    ax.grid(True)
    ax.set_xticks([])
    ax.tick_params(axis="y", labelsize=26 if tui else 8)
    if tui:
        from matplotlib.ticker import MaxNLocator

        ax.yaxis.set_major_locator(MaxNLocator(5))
        axv.yaxis.set_major_locator(MaxNLocator(3))
    for i, (_, r) in enumerate(d.iterrows()):
        color = GREEN if r["Close"] >= r["Open"] else RED
        axv.bar(i, r["Volume"], color=color, width=width, alpha=0.7)
    axv.set_ylabel("" if tui else "Vol", fontsize=8)
    axv.grid(True)
    axv.tick_params(axis="y", labelsize=8, labelleft=not tui)
    dates = [idx.strftime("%m/%d") for idx in d.index]
    step = max(1, len(d) // (5 if tui else 8))
    axv.set_xticks(x[::step])
    axv.set_xticklabels(dates[::step], fontsize=24 if tui else 8)
    fig.savefig(out_path, facecolor="black")
    plt.close(fig)
    return out_path


def _gf_series(fin: pd.DataFrame | None, rows: dict[str, str]) -> pd.DataFrame:
    """Pull revenue / net income / EPS rows from a yfinance financials
    frame (columns are period ends, newest first). Returns a frame with
    periods ascending and columns revenue, net_income, eps (NaN if absent).
    """
    out = pd.DataFrame()
    if fin is None or fin.empty:
        return out
    rev_row = rows.get("revenue")
    ni_row = rows.get("net_income")
    eps_row = rows.get("eps")
    gp_row = rows.get("gross_profit")
    oi_row = rows.get("operating_income")
    data = {}
    for col, row in (
        ("revenue", rev_row),
        ("net_income", ni_row),
        ("eps", eps_row),
        ("gross_profit", gp_row),
        ("operating_income", oi_row),
    ):
        if row and row in fin.index:
            data[col] = pd.to_numeric(fin.loc[row], errors="coerce")
    if not data:
        return out
    out = pd.DataFrame(data).sort_index()
    return out


@_render_locked
def render_gf_chart(
    ticker: str, fin_data: dict, out_path: Path, tui: bool = False
) -> tuple[Path, list[str]]:
    """Fundamentals graph (Bloomberg GF): quarterly revenue + net income
    bars, EPS line, net margin line; annual if quarterly is unavailable.
    Returns (png_path, table_lines for the latest period)."""
    import matplotlib.pyplot as plt

    _mpl_style()
    q = _gf_series(
        fin_data.get("quarterly_income"),
        {
            "revenue": "Total Revenue",
            "net_income": "Net Income",
            "eps": "Diluted EPS",
            "gross_profit": "Gross Profit",
            "operating_income": "Operating Income",
        },
    )
    # yfinance uses "Operating Revenue" for some tickers (e.g. NVDA).
    if q.empty or "revenue" not in q.columns or "net_income" not in q.columns:
        q = _gf_series(
            fin_data.get("quarterly_income"),
            {
                "revenue": "Operating Revenue",
                "net_income": "Net Income",
                "eps": "Diluted EPS",
                "gross_profit": "Gross Profit",
                "operating_income": "Operating Income",
            },
        )
    period_label = "quarterly"
    if q.empty or len(q) < 4:
        q = _gf_series(
            fin_data.get("income"),
            {
                "revenue": "Total Revenue",
                "net_income": "Net Income",
                "eps": "Diluted EPS",
                "gross_profit": "Gross Profit",
                "operating_income": "Operating Income",
            },
        )
        if q.empty or "revenue" not in q.columns or "net_income" not in q.columns:
            q = _gf_series(
                fin_data.get("income"),
                {
                    "revenue": "Operating Revenue",
                    "net_income": "Net Income",
                    "eps": "Diluted EPS",
                    "gross_profit": "Gross Profit",
                    "operating_income": "Operating Income",
                },
            )
        period_label = "annual"
    if q.empty or "revenue" not in q.columns or "net_income" not in q.columns:
        raise ValueError("no revenue + net income series returned by yfinance")

    q = q.tail(12)
    q["net_margin"] = q["net_income"] / q["revenue"] * 100
    if "gross_profit" in q.columns:
        q["gross_margin"] = q["gross_profit"] / q["revenue"] * 100
    labels = [idx.strftime("%Y-%m") for idx in q.index]
    x = list(range(len(q)))

    fig, (ax, ax2) = plt.subplots(
        2,
        1,
        figsize=(13, 4.2) if tui else (14, 6.6),
        dpi=100,
        gridspec_kw={"height_ratios": [3, 2], "hspace": 0.35},
    )
    w = 0.4
    ax.bar([i - w / 2 for i in x], q["revenue"] / 1e9, width=w, color=BLUE, label="Revenue ($B)")
    ax.bar(
        [i + w / 2 for i in x],
        q["net_income"] / 1e9,
        width=w,
        color=GREEN,
        label="Net income ($B)",
    )
    if not tui:
        ax.set_title(
            f"{ticker} GF  --  fundamentals, {period_label} {q.index[0].date()} to "
            f"{q.index[-1].date()} [{fin_data.get('source', 'yfinance')}]",
            color=YELLOW,
            loc="left",
        )
        ax.legend(loc="upper left", facecolor="black", edgecolor=GRAY, labelcolor=WHITE)
    ax.set_ylabel("" if tui else "$B", fontsize=10)
    ax.grid(True)
    ax.set_xticks(x[::2] if tui else x)
    ax.set_xticklabels([lb[2:] for lb in labels[::2]] if tui else labels, fontsize=22 if tui else 8)
    ax.tick_params(axis="y", labelsize=24 if tui else 8)
    ax2.plot(
        x,
        q["net_margin"].values,
        color=WHITE,
        marker="o",
        markersize=6 if tui else 3,
        linewidth=2.6 if tui else 1.5,
        label="Net margin %",
    )
    if "gross_margin" in q.columns:
        ax2.plot(
            x,
            q["gross_margin"].values,
            color=ORANGE,
            marker="o",
            markersize=6 if tui else 3,
            linewidth=2.6 if tui else 1.5,
            label="Gross margin %",
        )
    ax2.set_ylabel("" if tui else "Margin %", fontsize=10)
    ax2.grid(True)
    if not tui:
        ax2.legend(loc="upper left", facecolor="black", edgecolor=GRAY, labelcolor=WHITE)
    ax2.set_xticks(x[::2] if tui else x)
    ax2.set_xticklabels(
        [lb[2:] for lb in labels[::2]] if tui else labels, fontsize=22 if tui else 8
    )
    ax2.tick_params(axis="y", labelsize=22 if tui else 8)
    if tui:
        from matplotlib.ticker import MaxNLocator

        ax.yaxis.set_major_locator(MaxNLocator(4))
        ax2.yaxis.set_major_locator(MaxNLocator(4))
    if "eps" in q.columns and q["eps"].notna().any():
        ax3 = ax2.twinx()
        ax3.plot(
            x,
            q["eps"].values,
            color=YELLOW,
            marker="s",
            markersize=6 if tui else 3,
            linewidth=2.6 if tui else 1.5,
            label="Diluted EPS",
        )
        ax3.set_ylabel("" if tui else "EPS", color=YELLOW, fontsize=10)
        ax3.tick_params(axis="y", labelcolor=YELLOW, labelsize=20 if tui else 8)
    fig.savefig(out_path, facecolor="black")
    plt.close(fig)

    last = q.iloc[-1]
    prev = q.iloc[-2] if len(q) > 1 else None

    def pop_change(cur, old):
        # Period-over-period change vs the previous period (not YoY).
        if old is None or pd.isna(old) or pd.isna(cur) or old <= 0:
            return "n/a"
        return f"{(cur / old - 1) * 100:+.1f}%"

    table = [f"GF {ticker} -- latest {period_label} period ({q.index[-1].date()})"]
    table.append(
        f"  Revenue     {last['revenue'] / 1e9:,.2f}B"
        + (f"  (prev {pop_change(last['revenue'], prev['revenue'])})" if prev is not None else "")
    )
    table.append(
        f"  Net income  {last['net_income'] / 1e9:,.2f}B"
        + (
            f"  (prev {pop_change(last['net_income'], prev['net_income'])})"
            if prev is not None
            else ""
        )
    )
    table.append(f"  Net margin  {last['net_margin']:.1f}%")
    if "gross_margin" in q.columns and pd.notna(last["gross_margin"]):
        table.append(f"  Gross margin {last['gross_margin']:.1f}%")
    if "eps" in q.columns and pd.notna(last["eps"]):
        table.append(
            f"  Diluted EPS {last['eps']:.2f}"
            + (f"  (prev {pop_change(last['eps'], prev['eps'])})" if prev is not None else "")
        )
    return out_path, table


# ---------------------------------------------------------------- KPI
# company-specific company-specific metrics: the operating
# numbers generic financials miss (Uber insurance reserves, AWS sales,
# Reality Labs, Data Center revenue...), one small chart per metric,
# each titled with its latest value + YoY change. Max ~6 charts.
#
# Data, free only, never invented, a KPI with no data is omitted:
#  - SEC EDGAR company facts API (data.sec.gov) serves standard-taxonomy
#    concepts only: no extension concepts, no segment dimensions. Used
#    for Adobe RPO (us-gaap:RevenueRemainingPerformanceObligation).
#  - SEC EDGAR filing inline-XBRL instances (10-K/10-Q primary .htm):
#    extension concepts (uber:InsuranceReserveCurrent) and
#    segment-dimension facts (AWS, Reality Labs, Data Center...).
#  - Uber MAPC / Trips / Gross Bookings are not XBRL-tagged at all; they
#    come from the MD&A key-metrics table in the same filings.
#  - Generic fallback (tickers with no usable curated KPI): largest
#    income-statement + balance-sheet items from yfinance financials.

KPI_CACHE_DIR = Path(__file__).resolve().parent / "kpi_cache"
KPI_CACHE_TTL_SECONDS = 24 * 3600

# Inline-XBRL regexes tolerate single-quoted attributes and any
# attribute order. Member capture includes typedMember (a typed
# dimension must not vanish and make a subtotal look consolidated).
_XBRL_CTX_RE = re.compile(
    r"<xbrli:context\b[^>]*\bid\s*=\s*(?:\"([^\"]+)\"|'([^']+)')[^>]*>(.*?)</xbrli:context>",
    re.S,
)
_XBRL_INSTANT_RE = re.compile(r"<xbrli:instant>([^<]+)</xbrli:instant>")
_XBRL_START_RE = re.compile(r"<xbrli:startDate>([^<]+)</xbrli:startDate>")
_XBRL_END_RE = re.compile(r"<xbrli:endDate>([^<]+)</xbrli:endDate>")
_XBRL_MEMBER_RE = re.compile(
    r"<xbrldi:explicitMember\b[^>]*\bdimension\s*=\s*(?:\"([^\"]+)\"|'([^']+)')[^>]*>"
    r"([^<]+)</xbrldi:explicitMember>"
)
_XBRL_TYPED_RE = re.compile(
    r"<xbrldi:typedMember\b[^>]*\bdimension\s*=\s*(?:\"([^\"]+)\"|'([^']+)')[^>]*>"
    r"(.*?)</xbrldi:typedMember>",
    re.S,
)
_XBRL_UNIT_RE = re.compile(
    r"<xbrli:unit\b[^>]*\bid\s*=\s*(?:\"([^\"]+)\"|'([^']+)')[^>]*>(.*?)</xbrli:unit>", re.S
)
_XBRL_MEASURE_RE = re.compile(r"<xbrli:measure>([^<]+)</xbrli:measure>")
_XBRL_FACT_RE = re.compile(r"<ix:nonFraction\b([^>]*)>(.*?)</ix:nonFraction>", re.S)
_XBRL_CONT_RE = re.compile(r"<ix:continuation\b([^>]*)>(.*?)</ix:continuation>", re.S)
_XBRL_ATTR_RE = re.compile(r"(\w[\w:.-]*)\s*=\s*(?:\"([^\"]*)\"|'([^']*)')")


def _xbrl_attrs(text: str) -> dict:
    return {
        m.group(1): (m.group(2) if m.group(2) is not None else m.group(3))
        for m in _XBRL_ATTR_RE.finditer(text)
    }


# Curated KPI map. Each spec is resolved against live SEC EDGAR data;
# a spec with no data is omitted (listed under "Omitted" in the output).
# "concepts": XBRL (taxonomy, concept) pairs, tried in order; "member":
# exact segment member name (or "members": list of exact alternatives,
# for issuers that renamed a member) matched against the context's
# segment members -- never a substring; "combine": "sum" adds the
# listed concepts per period (insurance reserves).
# "mda": Uber MD&A table metric. "companyfacts": company facts API.
KPI_MAP = {
    "UBER": [
        {
            "label": "Insurance reserves",
            "concepts": [
                ("uber", "InsuranceReserveCurrent"),
                ("uber", "InsuranceReserveNoncurrent"),
            ],
            "combine": "sum",
            "fmt": "money",
            "source": "SEC EDGAR XBRL (10-K/10-Q)",
        },
        {
            "label": "Gross bookings",
            "mda": "gross_bookings",
            "fmt": "money",
            "source": "SEC EDGAR MD&A (10-K/10-Q)",
        },
        {
            "label": "Trips",
            "mda": "trips",
            "fmt": "count",
            "source": "SEC EDGAR MD&A (10-K/10-Q)",
        },
        {
            "label": "Monthly active platform consumers",
            "mda": "mapc",
            "fmt": "count",
            "source": "SEC EDGAR MD&A (10-K/10-Q)",
        },
        {
            "label": "Take rate (revenue / gross bookings)",
            "take_rate": {"num_concepts": [("us-gaap", "Revenues")], "den_mda": "gross_bookings"},
            "fmt": "pct",
            "source": "SEC EDGAR XBRL + MD&A",
        },
    ],
    "AMZN": [
        {
            "label": "AWS net sales",
            "concepts": [("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax")],
            "member": "AmazonWebServicesSegmentMember",
            "fmt": "money",
            "source": "SEC EDGAR XBRL (10-K/10-Q)",
        },
        {
            "label": "AWS operating income",
            "concepts": [("us-gaap", "OperatingIncomeLoss")],
            "member": "AmazonWebServicesSegmentMember",
            "fmt": "money",
            "source": "SEC EDGAR XBRL (10-K/10-Q)",
        },
        {
            "label": "Advertising services revenue",
            "concepts": [("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax")],
            "member": "AdvertisingMember",
            "fmt": "money",
            "source": "SEC EDGAR XBRL (10-K/10-Q)",
        },
        {
            "label": "Online stores revenue",
            "concepts": [("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax")],
            "member": "OnlineStoresMember",
            "fmt": "money",
            "source": "SEC EDGAR XBRL (10-K/10-Q)",
        },
        {
            "label": "Third-party seller services revenue",
            "concepts": [("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax")],
            "member": "ThirdPartySellerServicesMember",
            "fmt": "money",
            "source": "SEC EDGAR XBRL (10-K/10-Q)",
        },
        {
            "label": "Subscription services revenue",
            "concepts": [("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax")],
            "member": "SubscriptionServicesMember",
            "fmt": "money",
            "source": "SEC EDGAR XBRL (10-K/10-Q)",
        },
    ],
    "META": [
        {
            "label": "Family of Apps revenue",
            "concepts": [("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax")],
            "member": "FamilyOfAppsMember",
            "fmt": "money",
            "source": "SEC EDGAR XBRL (10-K/10-Q)",
        },
        {
            "label": "Family of Apps operating income",
            "concepts": [("us-gaap", "OperatingIncomeLoss")],
            "member": "FamilyOfAppsMember",
            "fmt": "money",
            "source": "SEC EDGAR XBRL (10-K/10-Q)",
        },
        {
            "label": "Reality Labs revenue",
            "concepts": [("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax")],
            "member": "RealityLabsMember",
            "fmt": "money",
            "source": "SEC EDGAR XBRL (10-K/10-Q)",
        },
        {
            "label": "Reality Labs operating loss",
            "concepts": [("us-gaap", "OperatingIncomeLoss")],
            "member": "RealityLabsMember",
            "fmt": "money",
            "source": "SEC EDGAR XBRL (10-K/10-Q)",
        },
    ],
    # NVDA changed its revenue-by-market-platform presentation in
    # FY27 Q1 (period ended 2026-04-26), recasting comparatives:
    # Data Center (Hyperscale + AI Clouds, Industrial, & Enterprise)
    # and Edge Computing replaced Gaming / Professional
    # Visualization / Automotive / OEM, whose members no longer
    # appear in current filings (verified live Dec 11, 2026 against
    # the 10-Q for the quarter ended 2026-10-25). The old specs
    # therefore froze at FY26 Q4; these are the exact current
    # ProductOrServiceAxis member names.
    "NVDA": [
        {
            "label": "Data Center revenue",
            "concepts": [("us-gaap", "Revenues")],
            "members": ["DataCenterMember"],
            "fmt": "money",
            "source": "SEC EDGAR XBRL (10-K/10-Q)",
        },
        {
            "label": "Data Center: Hyperscale revenue",
            "concepts": [("us-gaap", "Revenues")],
            "members": ["HyperscaleMember"],
            "fmt": "money",
            "source": "SEC EDGAR XBRL (10-K/10-Q)",
        },
        {
            "label": "Data Center: AI Clouds, Industrial & Enterprise revenue",
            "concepts": [("us-gaap", "Revenues")],
            "members": ["AICloudsIndustrialEnterpriseMember"],
            "fmt": "money",
            "source": "SEC EDGAR XBRL (10-K/10-Q)",
        },
        {
            "label": "Edge Computing revenue",
            "concepts": [("us-gaap", "Revenues")],
            "members": ["EdgeComputingMember"],
            "fmt": "money",
            "source": "SEC EDGAR XBRL (10-K/10-Q)",
        },
    ],
    "AVGO": [
        {
            "label": "Semiconductor Solutions revenue",
            "concepts": [("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax")],
            "member": "SemiconductorSolutions",
            "fmt": "money",
            "source": "SEC EDGAR XBRL (10-K/10-Q)",
        },
        {
            "label": "Semiconductor Solutions operating income",
            "concepts": [("us-gaap", "OperatingIncomeLoss")],
            "member": "SemiconductorSolutions",
            "fmt": "money",
            "source": "SEC EDGAR XBRL (10-K/10-Q)",
        },
        {
            "label": "Infrastructure Software revenue",
            "concepts": [("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax")],
            "member": "InfrastructureSoftware",
            "fmt": "money",
            "source": "SEC EDGAR XBRL (10-K/10-Q)",
        },
        {
            "label": "Infrastructure Software operating income",
            "concepts": [("us-gaap", "OperatingIncomeLoss")],
            "member": "InfrastructureSoftware",
            "fmt": "money",
            "source": "SEC EDGAR XBRL (10-K/10-Q)",
        },
    ],
    "GOOG": [
        {
            "label": "YouTube advertising revenue",
            "concepts": [("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax")],
            "member": "YouTube",
            "fmt": "money",
            "source": "SEC EDGAR XBRL (10-K/10-Q)",
        },
        {
            "label": "Google Cloud revenue",
            "concepts": [("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax")],
            "member": "GoogleCloud",
            "fmt": "money",
            "source": "SEC EDGAR XBRL (10-K/10-Q)",
        },
    ],
    "ADBE": [
        {
            "label": "Remaining performance obligations",
            "companyfacts": ("us-gaap", "RevenueRemainingPerformanceObligation"),
            "fmt": "money",
            "source": "SEC EDGAR company facts API",
        },
        {
            "label": "Digital Media segment revenue",
            "concepts": [("us-gaap", "Revenues")],
            "member": "DigitalMedia",
            "fmt": "money",
            "source": "SEC EDGAR XBRL (10-K/10-Q)",
        },
    ],
}


def _cf_spec(label, concept, fmt="money"):
    return {
        "label": label,
        "companyfacts": ("us-gaap", concept),
        "fmt": fmt,
        "source": "SEC EDGAR company facts API",
    }


# Watchlist preset KPI packs (Anurag main stocks, Dec 18, 2026):
# per-stock adjustments he asks repeatedly, encoded once.
KPI_MAP.setdefault(
    "NOW",
    [
        _cf_spec("Stock-based compensation", "ShareBasedCompensation"),
        {
            # SBC expense allocated by function (dimensioned
            # ShareBasedCompensation facts in the filing, summed)
            # over quarterly revenue. The dimension-free company
            # facts value is the cash-flow addback and runs lower
            # (Q1 2026: $547M addback vs $558M expense on $3,770M
            # revenue, 14.5% vs 14.8%; verified live Dec 18, 2026
            # against the 10-Qs for Q1-Q3 2026).
            "label": "SBC % of revenue",
            "sbc_pct_revenue": True,
            "fmt": "pct",
            "source": "SEC EDGAR XBRL (SBC expense by function / revenue)",
        },
        _cf_spec("Remaining performance obligations", "RevenueRemainingPerformanceObligation"),
        _cf_spec("Operating cash flow", "NetCashProvidedByUsedInOperatingActivities"),
    ],
)
KPI_MAP.setdefault(
    "NFLX",
    [
        _cf_spec("Operating cash flow", "NetCashProvidedByUsedInOperatingActivities"),
        _cf_spec("Stock-based compensation", "ShareBasedCompensation"),
        _cf_spec("Content assets, net", "FiniteLivedIntangibleAssetsNet"),
    ],
)
KPI_MAP.setdefault(
    "MSFT",
    [
        _cf_spec("Capital expenditures", "PaymentsToAcquirePropertyPlantAndEquipment"),
        _cf_spec("Stock-based compensation", "ShareBasedCompensation"),
        _cf_spec("Remaining performance obligations", "RevenueRemainingPerformanceObligation"),
    ],
)
KPI_MAP["META"] = KPI_MAP.get("META", []) + [
    _cf_spec("Capital expenditures", "PaymentsToAcquirePropertyPlantAndEquipment"),
    _cf_spec("Stock-based compensation", "ShareBasedCompensation"),
]
KPI_MAP.setdefault(
    "BRKB",
    [
        _cf_spec("Operating cash flow", "NetCashProvidedByUsedInOperatingActivities"),
        _cf_spec("Cash and equivalents", "CashAndCashEquivalentsAtCarryingValue"),
    ],
)
KPI_MAP.setdefault(
    "COST",
    [
        _cf_spec("Operating cash flow", "NetCashProvidedByUsedInOperatingActivities"),
        _cf_spec("Capital expenditures", "PaymentsToAcquirePropertyPlantAndEquipment"),
    ],
)
KPI_MAP.setdefault(
    "DLO",
    [
        _cf_spec("Operating cash flow", "NetCashProvidedByUsedInOperatingActivities"),
        _cf_spec("Stock-based compensation", "ShareBasedCompensation"),
    ],
)

KPI_MAP["GOOGL"] = KPI_MAP["GOOG"]  # same issuer, other share class
KPI_MAP["BRK-B"] = KPI_MAP["BRKB"]
KPI_MAP["BRK.B"] = KPI_MAP["BRKB"]


def _xbrl_parse_contexts(html: str) -> dict:
    """id -> {'end': date, 'start': date|None, 'members': frozenset of
    (dimension, member)}. Invalid dates skip the context (counted by
    omission) instead of raising out of the parser."""
    out = {}
    for m in _XBRL_CTX_RE.finditer(html):
        cid = m.group(1) or m.group(2)
        body = m.group(3)
        try:
            end = start = None
            mi = _XBRL_INSTANT_RE.search(body)
            if mi:
                end = _dt.date.fromisoformat(mi.group(1).strip()[:10])
            else:
                ms, me = _XBRL_START_RE.search(body), _XBRL_END_RE.search(body)
                if me:
                    end = _dt.date.fromisoformat(me.group(1).strip()[:10])
                if ms:
                    start = _dt.date.fromisoformat(ms.group(1).strip()[:10])
        except ValueError:
            continue
        if end is None:
            continue
        members = {(d or d2, v.strip()) for d, d2, v in _XBRL_MEMBER_RE.findall(body)}
        for d, d2, inner in _XBRL_TYPED_RE.findall(body):
            typed_val = re.sub(r"<[^>]+>", "", inner).strip()
            members.add((d or d2, f"typed:{typed_val}"))
        out[cid] = {"end": end, "start": start, "members": frozenset(members)}
    return out


def _xbrl_parse_units(html: str) -> dict:
    """unit id -> normalized measure ('USD', 'shares', 'pure',
    'USD/shares', ...). Divide units join numerator/denominator."""
    out = {}
    for m in _XBRL_UNIT_RE.finditer(html):
        uid, body = (m.group(1) or m.group(2)), m.group(3)
        measures = [x.strip().split(":")[-1] for x in _XBRL_MEASURE_RE.findall(body)]
        if not measures:
            continue
        if "<xbrli:divide>" in body and len(measures) >= 2:
            out[uid] = f"{measures[0]}/{measures[1]}"
        else:
            out[uid] = measures[0]
    return out


# ixt transform formats this parser understands. Anything else (e.g.
# num-words) is rejected rather than misread.
_XBRL_OK_FORMATS = {
    "ixt:num-dot-decimal",
    "ixt:num-comma-decimal",
    "ixt:num-dot-decimal-apostrophe",
    "ixt:zerodash",
    "ixt:num-unit-decimal",
}


def _xbrl_parse_value(text: str, attrs: dict):
    fmt = attrs.get("format", "")
    if fmt and fmt not in _XBRL_OK_FORMATS:
        return None
    t = _html.unescape(re.sub(r"<[^>]+>", "", text)).strip()
    if fmt == "ixt:zerodash" or t in ("-", "--", "\u2014", "\u2013"):
        return 0.0  # zero-dash means reported zero
    if not t:
        return None
    neg = attrs.get("sign") == "-"
    t = t.replace(",", "").replace("$", "").replace("%", "").strip()
    if t.startswith("(") and t.endswith(")"):
        neg = True
        t = t[1:-1]
    try:
        v = float(t)
    except ValueError:
        return None
    if not math.isfinite(v):
        return None
    scale = attrs.get("scale")
    if scale:
        try:
            v *= 10 ** int(scale)
        except ValueError:
            return None
    return -v if neg else v


def _xbrl_parse_facts(html: str, contexts: dict | None = None) -> list[dict]:
    """ix:nonFraction facts: name, end, start, members, value, unit
    (unit resolved to its measure, e.g. 'USD'). Continuations
    (continuedAt / ix:continuation) are joined; nested markup inside
    a fact is stripped."""
    if contexts is None:
        contexts = _xbrl_parse_contexts(html)
    units = _xbrl_parse_units(html)
    continuations = {}
    for m in _XBRL_CONT_RE.finditer(html):
        attrs = _xbrl_attrs(m.group(1))
        if attrs.get("id"):
            continuations[attrs["id"]] = (m.group(2), attrs.get("continuedAt"))
    out = []
    for m in _XBRL_FACT_RE.finditer(html):
        attrs = _xbrl_attrs(m.group(1))
        name = attrs.get("name")
        ctx = contexts.get(attrs.get("contextRef", ""))
        if not name or ctx is None:
            continue
        text = m.group(2)
        seen_cont = set()
        cont_id = attrs.get("continuedAt")
        while cont_id and cont_id in continuations and cont_id not in seen_cont:
            seen_cont.add(cont_id)
            chunk, cont_id = continuations[cont_id]
            text += chunk
        val = _xbrl_parse_value(text, attrs)
        if val is None:
            continue
        out.append(
            {
                "name": name,
                "end": ctx["end"],
                "start": ctx["start"],
                "members": ctx["members"],
                "value": val,
                "unit": units.get(attrs.get("unitRef", ""), ""),
            }
        )
    return out


def _dur_class(start, end) -> str:
    """'instant' | 'qtr' | 'ytd9' | 'annual' | 'other'. Shared by KPI
    and FC. Quarter is 80-100 days so 14-week quarters in 53-week
    years (~97d) classify as quarters."""
    if start is None:
        return "instant"
    days = (end - start).days
    if 80 <= days <= 100:
        return "qtr"
    if 255 <= days <= 295:
        return "ytd9"
    if 350 <= days <= 380:
        return "annual"
    return "other"


def _merge_filing_points(
    store: dict,
    facts: list[dict],
    concepts: list[str],
    member: str | list[str] | tuple[str, ...] | None,
    combine: str | None = None,
    expected_unit: str = "USD",
):
    """Fold one filing's facts into store: (start, end, dur_class) ->
    value. Filings are processed newest-first and never overwrite a
    key, so the newest filing (amendments included) wins.

    Guards: unit must equal expected_unit; an aggregate spec (member
    None) accepts only dimension-free facts; a member spec accepts
    only facts whose single dimension member matches exactly
    ('YouTube' or 'YouTubeMember', never a substring sub-split).
    `member` may be a list of exact alternatives (a renamed member);
    each alternative still matches exactly, with the same optional
    'Member' suffix rule. Conflicting values for the same key within
    one filing omit the key instead of first-in-document winning."""
    if member is None:
        member_names: set[str] | None = None
    else:
        names = [member] if isinstance(member, str) else list(member)
        member_names = {n for name in names for n in (name, f"{name}Member")}
    per_concept = []
    for concept in concepts:
        pts: dict = {}
        conflicts: set = set()
        for f in facts:
            if f["name"] != concept:
                continue
            if expected_unit and f.get("unit") != expected_unit:
                continue
            if member_names is None:
                if f["members"]:
                    continue
            else:
                if len(f["members"]) != 1:
                    continue
                ((_dim, mem),) = tuple(f["members"])
                if mem.split(":")[-1] not in member_names:
                    continue
            dc = _dur_class(f["start"], f["end"])
            if dc == "other":
                continue
            key = (f["start"], f["end"], dc)
            if key in pts and pts[key] != f["value"]:
                conflicts.add(key)
            else:
                pts[key] = f["value"]
        for key in conflicts:
            pts.pop(key, None)
        per_concept.append(pts)
    if combine == "sum" and len(per_concept) > 1:
        keys = set(per_concept[0])
        for pts in per_concept[1:]:
            keys &= set(pts)
        for key in keys:
            store.setdefault(key, sum(pts[key] for pts in per_concept))
        return
    for pts in per_concept:
        for key, v in pts.items():
            store.setdefault(key, v)


def _sbc_expense_period_sums(facts: list[dict]) -> dict:
    """{(start, end): total} SBC expense for one filing: the sum of
    dimensioned us-gaap:ShareBasedCompensation facts (expense
    allocated by function: cost of revenue, sales and marketing,
    R&D, G&A). The dimension-free fact is the cash-flow addback,
    a different (lower) number, and is excluded here.

    Identical facts repeated across tables count once. The same
    member set carrying two different values for one period is a
    conflict and omits that period rather than guessing. A period
    with fewer than two member sets is omitted: a single dimensioned
    fact is a component, not the total."""
    per_member: dict = {}
    conflicts: set = set()
    for f in facts:
        if f["name"] != "us-gaap:ShareBasedCompensation":
            continue
        if f.get("unit") != "USD" or f["start"] is None or not f["members"]:
            continue
        key = (f["start"], f["end"], f["members"])
        if key in per_member and per_member[key] != f["value"]:
            conflicts.add((f["start"], f["end"]))
        else:
            per_member[key] = f["value"]
    totals: dict = {}
    member_counts: dict = {}
    for (start, end, _members), val in per_member.items():
        totals[(start, end)] = totals.get((start, end), 0.0) + val
        member_counts[(start, end)] = member_counts.get((start, end), 0) + 1
    return {
        key: val for key, val in totals.items() if key not in conflicts and member_counts[key] >= 2
    }


def _sbc_pct_revenue_series(sbc_rows: list[dict], revenue_pts: list[tuple]):
    """Quarterly SBC % of revenue: ([(end, pct)], derived_ends).

    sbc_rows are cumulative/direct expense rows (start, end, val,
    filed) as _fc_quarterly takes; revenue_pts are quarterly
    (end, value, filed) points. Periods match by quarter end, both
    sides quarterly, so a YTD numerator never divides a quarterly
    denominator. Q4 expense derived as FY minus 9M is reported in
    derived_ends. Points outside 0-100% are omitted as manufactured
    (mismatched periods), never printed."""
    rev_by_end = {p[0]: p[1] for p in revenue_pts}
    direct_ends = {
        r["end"]
        for r in sbc_rows
        if r["start"] is not None and _dur_class(r["start"], r["end"]) == "qtr"
    }
    pts = []
    derived_ends = set()
    for end, sbc, _filed in _fc_quarterly(sbc_rows):
        rev = rev_by_end.get(end)
        if not rev or rev <= 0:
            continue
        pct = sbc / rev * 100
        if not math.isfinite(pct) or not 0 < pct <= 100:
            continue
        pts.append((end, pct))
        if end not in direct_ends:
            derived_ends.add(end)
    return pts, derived_ends


def _cumulative_rows_from_facts(facts: list[dict], concept: str, filed: str) -> dict:
    """{(start, end): (value, filed)} for one dimension-free USD
    duration concept in one filing (a cumulative cash-flow line
    such as uber:IncreaseDecreaseInInsuranceReserve, tagged YTD in
    10-Qs and annual in 10-Ks). Dimensioned facts are subtotals and
    excluded; conflicting values for one period omit that period."""
    out: dict = {}
    conflicts: set = set()
    for f in facts:
        if f["name"] != concept:
            continue
        if f.get("unit") != "USD" or f["start"] is None or f["members"]:
            continue
        key = (f["start"], f["end"])
        if key in out and out[key][0] != f["value"]:
            conflicts.add(key)
        else:
            out[key] = (f["value"], filed)
    for key in conflicts:
        out.pop(key, None)
    return out


def _assemble_series(points_by_key: dict):
    """points_by_key: (start, end, dur_class) -> value.
    Returns (period_label, [(end, value), ...], derived_ends) or None.
    Quarterly preferred; Q4 derived as FY minus 9M only when both
    share the fiscal-year start, and sign-flip Q4s (profitable year,
    loss Q4) are accepted and reported in derived_ends. Annual when
    quarterly is too thin."""
    instant = sorted((e, v) for (_st, e, dc), v in points_by_key.items() if dc == "instant")
    if len(instant) >= 4:
        pts = instant[-12:]
        gaps = sorted((pts[i + 1][0] - pts[i][0]).days for i in range(len(pts) - 1))
        label = "quarterly" if gaps and gaps[len(gaps) // 2] <= 120 else "annual"
        return label, pts, set()

    def by_end(dc_want):
        out, ambiguous = {}, set()
        for (st, e, dc), v in points_by_key.items():
            if dc != dc_want:
                continue
            if e in out and out[e] != (st, v):
                ambiguous.add(e)
            else:
                out[e] = (st, v)
        for e in ambiguous:
            out.pop(e, None)
        return out

    qtr = {e: v for e, (_st, v) in by_end("qtr").items()}
    ytd9 = by_end("ytd9")
    annual = by_end("annual")
    derived = dict(qtr)
    derived_ends: set = set()
    for a_end, (a_start, a_val) in annual.items():
        if a_end in derived:
            continue
        for y_end, (y_start, y_val) in ytd9.items():
            if y_start != a_start:
                continue  # 9M must share the fiscal-year start
            if 60 <= (a_end - y_end).days <= 110:
                derived[a_end] = a_val - y_val
                derived_ends.add(a_end)
                break
    pts = sorted(derived.items())
    if len(pts) >= 6:
        return "quarterly", pts[-12:], derived_ends
    if len(annual) >= 3:
        return "annual", sorted((e, v) for e, (_st, v) in annual.items())[-8:], set()
    if len(pts) >= 2:
        return "quarterly", pts[-12:], derived_ends
    return None


def _vintage_change_note(rows: list[dict], ocf_unchanged: bool = False) -> str:
    """Footnote when a prior period value changed between filing
    vintages (same start/end, earliest filed vs latest filed).
    Accounting presentation changes and restatements rewrite
    comparatives; investors should not read them as economic
    change. Only claims no cash impact when operating cash flow
    vintages are verified unchanged by the caller."""
    by_period: dict = {}
    for r in rows:
        try:
            end = _dt.date.fromisoformat(str(r.get("end"))[:10])
            start = _dt.date.fromisoformat(str(r["start"])[:10]) if r.get("start") else None
            val = float(r["val"])
        except Exception:
            continue
        if not math.isfinite(val):
            continue
        by_period.setdefault((start, end), []).append((str(r.get("filed", "")), val))
    if not by_period:
        return ""
    # Only flag restatements inside the displayed window: last 5
    # years of periods. Older vintage rewrites are noise.
    latest_end = max(end for (_st, end) in by_period)
    cutoff = latest_end - _dt.timedelta(days=5 * 365)
    worst = None
    for (_start, end), vintages in by_period.items():
        if end < cutoff:
            continue
        vintages.sort()
        (first_filed, first_val), (last_filed, last_val) = vintages[0], vintages[-1]
        if first_filed == last_filed or first_val == 0:
            continue
        pct = (last_val / first_val - 1) * 100
        # Sanity cap: sign flips and tiny-base blowups are tagging
        # artifacts, not readable restatements.
        if abs(pct) < 0.5 or abs(pct) > 200 or (first_val < 0) != (last_val < 0):
            continue
        if worst is None or abs(pct) > abs(worst[0]):
            worst = (pct, end, last_filed)
    if worst is None:
        return ""
    pct, end, last_filed = worst
    note = (
        f"* prior period {end} restated {pct:+.1f}% in filing of {last_filed} "
        "vs first filed; accounting change, not new economics"
    )
    if ocf_unchanged:
        note += "; operating cash flow unchanged across vintages, no cash impact"
    return note


def _ocf_vintages_unchanged(gaap: dict) -> bool:
    entry = gaap.get("NetCashProvidedByUsedInOperatingActivities") or {}
    rows = entry.get("units", {}).get("USD", [])
    return bool(rows) and not _vintage_change_note(rows)


def _concept_vintage_note(gaap: dict, concepts: list[str]) -> str:
    ocf_ok = _ocf_vintages_unchanged(gaap)
    for concept in concepts:
        entry = gaap.get(concept) or {}
        for rows in entry.get("units", {}).values():
            note = _vintage_change_note(rows, ocf_unchanged=ocf_ok)
            if note:
                return note
    return ""


def _fetch_companyfacts_series(ticker: str, taxonomy: str, concept: str, unit: str = "USD"):
    """Series from data.sec.gov company facts API. Returns
    (period_label, [(end, value)], vintage_note). Deduped by
    (start, end) keeping
    the latest filed value; equal-filed conflicts are omitted. The
    label comes from actual period durations/spacing, never assumed
    quarterly. Standard taxonomy only."""
    cik = _ticker_to_cik(ticker)
    if not cik:
        return "quarterly", [], ""
    data = _sec_fetch_json(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json", timeout=30)
    gaap = data.get("facts", {}).get(taxonomy, {})
    entry = gaap.get(concept)
    if not entry:
        return "quarterly", [], ""
    note = _concept_vintage_note(gaap, [concept]) if taxonomy == "us-gaap" else ""
    best: dict = {}
    conflicts: set = set()
    for v in entry.get("units", {}).get(unit, []):
        try:
            end = _dt.date.fromisoformat(str(v.get("end"))[:10])
            start = _dt.date.fromisoformat(str(v["start"])[:10]) if v.get("start") else None
            val = float(v["val"])
        except Exception:
            continue
        if not math.isfinite(val):
            continue
        dc = _dur_class(start, end)
        if dc == "other" and start is not None and 160 <= (end - start).days <= 200:
            dc = "ytd6"  # cumulative H1, for quarter derivation
        if dc == "other":
            continue
        key = (start, end)
        filed = str(v.get("filed", ""))
        cur = best.get(key)
        if cur is None or filed > cur[0]:
            best[key] = (filed, val, dc)
            conflicts.discard(key)
        elif filed == cur[0] and val != cur[1]:
            conflicts.add(key)
    for key in conflicts:
        best.pop(key, None)
    # Derive quarters from cumulative YTD chains (Q1, H1, 9M, FY
    # sharing a fiscal-year start), like _fc_quarterly. Cumulative
    # filers otherwise show only Q1 points labelled quarterly.
    chains: dict = {}
    for (st, e), (_f, val, dc) in best.items():
        if st is not None:
            chains.setdefault(st, []).append((e, val))
    derived: dict = {}
    for chain in chains.values():
        chain.sort()
        for (pe, pv), (ce, cv) in zip(chain, chain[1:]):
            if 80 <= (ce - pe).days <= 100:
                derived.setdefault(ce, cv - pv)
    # Prefer one period class: instant, then quarterly, then annual.
    for want in ("instant", "qtr", "annual"):
        pts = sorted((e, val) for (_st, e), (_f, val, dc) in best.items() if dc == want)
        if len(pts) >= 3:
            if want == "annual":
                return "annual", pts[-8:], note
            if want == "qtr":
                merged = dict(derived)
                merged.update(dict(pts))  # reported quarters win
                return "quarterly", sorted(merged.items())[-12:], note
            gaps = sorted((pts[i + 1][0] - pts[i][0]).days for i in range(len(pts) - 1))
            label = "quarterly" if gaps and gaps[len(gaps) // 2] <= 120 else "annual"
            return label, pts[-12:], note
    return "quarterly", [], note


_MDA_Q_END = {"march": (3, 31), "june": (6, 30), "september": (9, 30), "december": (12, 31)}
_MDA_QTR_END = {3: (3, 31), 6: (6, 30), 9: (9, 30), 12: (12, 31)}


def _table_cells(html_table: str) -> list[str]:
    out = []
    for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", html_table, re.S):
        t = re.sub(r"<[^>]+>", "", c).replace("&nbsp;", " ").replace("&#160;", " ")
        t = re.sub(r"\s+", " ", t).strip()
        out.append(t)
    return out


def _table_rows(html_table: str, expand_colspan: bool = True) -> list[list[str]]:
    """Structural rows: list of cell lists. With expand_colspan,
    colspan is expanded with empty cells so column positions line
    up across rows. Without it, cells stay in document order --
    which is what Uber's MD&A tables need: a value sits in the
    last cell of its spanned column group (label colspan=3, then
    '$' colspan=3, then the number), so expanded positions are
    ragged across rows and cannot be column-matched."""
    rows = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html_table, re.S | re.I):
        cells = []
        for m in re.finditer(r"<t[dh]([^>]*)>(.*?)</t[dh]>", tr, re.S | re.I):
            attrs, inner = m.group(1), m.group(2)
            t = _html.unescape(re.sub(r"<[^>]+>", "", inner))
            t = t.replace("\xa0", " ")
            t = re.sub(r"\s+", " ", t).strip()
            cells.append(t)
            if expand_colspan:
                span = re.search(r'colspan\s*=\s*"?([0-9]+)', attrs)
                if span:
                    cells.extend([""] * max(0, int(span.group(1)) - 1))
        if cells:
            rows.append(cells)
    return rows


def _mda_unit_scale(html: str, table_start: int, table_html: str):
    """Verify the table's stated unit. Returns the multiplier, or
    None when no unit is stated in/near the table (reject, never
    assume millions).

    Search order: inside the table first (Uber puts '(In millions,
    except percentages...)' in the header row, past the first rows
    of markup), then the text between the previous table's end and
    this table (the section heading / caption), taking the mention
    nearest the table. A unit stated for some earlier table is
    never borrowed across a </table> boundary."""
    scales = {"thousands": 1e3, "millions": 1e6, "billions": 1e9}
    m = re.search(r"\(in (millions|thousands|billions)\b", table_html, re.I)
    if m:
        return scales[m.group(1).lower()]
    before = html[max(0, table_start - 20000) : table_start]
    boundary = before.lower().rfind("</table>")
    if boundary >= 0:
        before = before[boundary:]
    mentions = list(re.finditer(r"\(in (millions|thousands|billions)\b", before, re.I))
    if not mentions:
        mentions = list(re.finditer(r"\bin (millions|thousands|billions)\b", before, re.I))
    if not mentions:
        return None
    return scales[mentions[-1].group(1).lower()]


def _mda_num(tok: str):
    t = tok.replace(",", "").replace("$", "").strip()
    if not t or t in ("--", "\u2014", "%"):
        return None
    if t.startswith("(") and t.endswith(")"):
        t = "-" + t[1:-1]
    try:
        return float(t)
    except ValueError:
        return None


def _mda_label(cell: str) -> str:
    t = re.sub(r"&#\d+;", "", cell)
    t = re.sub(r"\(\d+\)", "", t)
    t = re.sub(r"\s+", " ", t).strip().lower()
    return t


def _mda_row_numbers(row: list[str]) -> list[float]:
    """Numeric cells after the label cell, in document order.
    '$', '%', and empty spacer cells are skipped, so a ragged
    colspan row like ['Gross Bookings (2)', '$', '49,740', '$',
    '59,819', '20', '%', ...] yields [49740, 59819, 20, ...]:
    prior period, current period, % change."""
    return [v for v in (_mda_num(c) for c in row[1:]) if v is not None]


def _mda_period_pair(row: list[str]):
    """(prior, current) values from a two-period MD&A row, or None.

    The third numeric, when present, is the row's stated % change;
    it must agree with the computed change (within rounding to a
    whole percent) or the row is rejected -- that cross-check is
    what stops a column-shifted parse from assigning the % change
    or a neighbouring column to a period."""
    nums = _mda_row_numbers(row)
    if len(nums) < 2:
        return None
    prior, current = nums[0], nums[1]
    if prior <= 0 or current <= 0:
        return None
    if len(nums) >= 3:
        stated_pct = nums[2]
        computed_pct = (current / prior - 1) * 100
        if abs(computed_pct - stated_pct) > 1.5:
            return None
    return prior, current


def _parse_uber_mda(html: str) -> dict:
    """Uber MD&A key-metrics tables, parsed structurally by row.
    Returns {'gross_bookings': {end: val}, 'trips': {...}, 'mapc':
    {...}, 'annual_trips': {year: val}} in actual units.

    A table is used only when its stated unit ('in millions' etc.)
    is found in the table or in the caption text before it, its
    header years/quarters parse, and each data row's values pass
    the % -change cross-check in _mda_period_pair; anything else is
    rejected rather than column-shifted into a wrong year or
    scale. Rows are read without colspan expansion: Uber's value
    cells sit at the end of spanned column groups, so expanded
    row widths are ragged (header 16 cells, MAPC row 9) and width
    matching rejects every row -- the Dec 11, 2026 pilot failure.
    Annual MAPC is not used (monthly average, not additive), so
    MAPC Q4s stay gaps."""
    out = {"gross_bookings": {}, "trips": {}, "mapc": {}, "annual_trips": {}}
    labels = {
        "monthly active platform consumers": "mapc",
        "trips": "trips",
        "gross bookings": "gross_bookings",
    }
    for tm in re.finditer(r"<table.*?</table>", html, re.S | re.I):
        tb = tm.group(0)
        rows = _table_rows(tb, expand_colspan=False)
        if not rows:
            continue
        joined = " ".join(c for row in rows for c in row)
        scale = _mda_unit_scale(html, tm.start(), tb)
        if scale is None:
            continue

        def header_years(row):
            return [int(c) for c in row if re.fullmatch(r"20\d\d", c)]

        # --- 10-K annual highlights ("Year Ended December 31") ---
        if (
            "Year Ended December 31" in joined
            and "Monthly Active Platform Consumers" in joined
            and "Three Months Ended" not in joined
        ):
            hdr = next((r for r in rows if len(header_years(r)) >= 2), None)
            if hdr is None:
                continue
            years = header_years(hdr)[:2]
            if years[0] == years[1]:
                continue
            for row in rows:
                if row and _mda_label(row[0]).startswith("trips"):
                    pair = _mda_period_pair(row)
                    if pair is not None:
                        for yr, v in zip(years, pair):
                            out["annual_trips"].setdefault(yr, v * scale)
                    break
            continue
        # --- 10-Q key metrics ("Three Months Ended <Month>") ---
        if "Monthly Active Platform Consumers" in joined and "Trips" in joined:
            hdr_idx = next(
                (
                    i
                    for i, r in enumerate(rows)
                    if any(c.startswith("Three Months Ended") for c in r)
                ),
                None,
            )
            if hdr_idx is None:
                continue
            hdr_text = " ".join(rows[hdr_idx])
            m = re.search(r"Three Months Ended\s+([A-Za-z]+)", hdr_text)
            month = m.group(1).lower() if m else None
            if month not in _MDA_Q_END:
                continue
            # Years may sit in the header row or the row under it.
            years = []
            for r in rows[hdr_idx : hdr_idx + 3]:
                ys = header_years(r)
                if len(ys) >= 2:
                    years = ys[:2]
                    break
            if len(years) < 2 or years[0] == years[1]:
                continue
            mm, dd = _MDA_Q_END[month]
            ends = [_dt.date(years[0], mm, dd), _dt.date(years[1], mm, dd)]
            for row in rows[hdr_idx + 1 :]:
                if not row:
                    continue
                lab = _mda_label(row[0])
                if lab.startswith("nine months ended"):
                    break
                key = next((k for p, k in labels.items() if lab.startswith(p)), None)
                if key is None:
                    continue
                pair = _mda_period_pair(row)
                if pair is not None:
                    for end, v in zip(ends, pair):
                        out[key].setdefault(end, v * scale)
            continue
        # --- 10-K quarterly segment table: GB = Mobility+Delivery+Freight ---
        hdr = next(
            (r for r in rows if sum(1 for c in r if re.fullmatch(r"Q[1-4] \d{4}", c)) >= 4),
            None,
        )
        if hdr is not None and any(r and r[0] == "Mobility" for r in rows):
            qlabels = [c for c in hdr if re.fullmatch(r"Q[1-4] \d{4}", c)]
            ends = []
            for q in qlabels:
                qn, yr = q.split()
                mm, dd = _MDA_QTR_END[{1: 3, 2: 6, 3: 9, 4: 12}[int(qn[1])]]
                ends.append(_dt.date(int(yr), mm, dd))
            seg = {}
            for row in rows:
                if row and row[0] in ("Mobility", "Delivery", "Freight"):
                    nums = _mda_row_numbers(row)
                    # Exactly one value per quarter column; an extra
                    # numeric (e.g. a total column) rejects the row
                    # rather than shifting quarters.
                    if len(nums) != len(ends) or any(v <= 0 for v in nums):
                        seg = {}
                        break
                    seg[row[0]] = nums
            if len(seg) == 3:
                for k, end in enumerate(ends):
                    total = sum(seg[r][k] for r in seg) * scale
                    out["gross_bookings"].setdefault(end, total)
    return out


_EDGAR_FORMS = {
    "10-Q",
    "10-K",
    "20-F",
    "40-F",
    "6-K",
    "10-Q/A",
    "10-K/A",
    "20-F/A",
    "40-F/A",
    "6-K/A",
}


def _edgar_filings(ticker: str, limit: int = 12) -> list:
    """Newest periodic filings incl. amendments and foreign forms
    (40-F/6-K): (form, filing_date, accession, primary_document),
    sorted by filing date descending so amendments are processed
    first and win over the originals they restate. Raises on fetch
    failure; the caller marks the result partial."""
    cik = _ticker_to_cik(ticker)
    if not cik:
        return []
    data = _sec_fetch_json(f"https://data.sec.gov/submissions/CIK{cik}.json", timeout=20)
    recent = data.get("filings", {}).get("recent", {})
    rows = []
    for form, fdate, acc, doc in zip(
        recent.get("form", []),
        recent.get("filingDate", []),
        recent.get("accessionNumber", []),
        recent.get("primaryDocument", []),
    ):
        if form in _EDGAR_FORMS and doc and str(doc).endswith((".htm", ".html")):
            try:
                _dt.date.fromisoformat(str(fdate)[:10])
            except ValueError:
                continue
            rows.append((form, str(fdate), str(acc), str(doc)))
    rows.sort(key=lambda r: r[1], reverse=True)
    return rows[:limit]


def _fetch_filing_html(cik: str, accession: str, primary_doc: str) -> str:
    acc_q = urllib.parse.quote(accession.replace("-", ""), safe="")
    doc_q = urllib.parse.quote(primary_doc, safe="")
    url = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc_q}/{doc_q}"
    return _sec_fetch_bytes(url, timeout=60, max_bytes=_MAX_HTML_BYTES).decode("utf-8", "ignore")


def _kpi_yoy(pts: list, period: str):
    """YoY % change: latest vs the point ~12 months earlier, matched
    by date. None when no such point exists or the base is zero or
    negative (a loss narrowing from -4 to -2 is not '-50% YoY')."""
    if len(pts) < 2:
        return None
    latest_end, cur = pts[-1][0], pts[-1][1]
    target = latest_end - _dt.timedelta(days=365)
    best = None
    for pt in pts[:-1]:
        end, val = pt[0], pt[1]
        gap = abs((end - target).days)
        if best is None or gap < best[0]:
            best = (gap, val)
    if best is None or best[0] > 14 or best[1] is None or best[1] <= 0:
        return None
    return (cur / best[1] - 1) * 100


def _fmt_compact(v: float, money: bool = False) -> str:
    sign = "-" if v < 0 else ""
    a = abs(v)
    if a >= 1e9:
        s = f"{a / 1e9:,.2f}B"
    elif a >= 1e6:
        s = f"{a / 1e6:,.1f}M"
    elif a >= 1e3:
        s = f"{a / 1e3:,.1f}K"
    else:
        s = f"{a:,.1f}"
    return f"{sign}${s}" if money else f"{sign}{s}"


def _fmt_kpi_value(v: float, fmt: str) -> str:
    if fmt == "pct":
        return f"{v:.1f}%"
    return _fmt_compact(v, money=(fmt == "money"))


def _kpi_period_label(end: _dt.date, period: str) -> str:
    """Label by actual period-end date. Calendar-quarter labels
    misidentify fiscal quarters (NVDA/AVGO/ADBE year ends)."""
    return end.isoformat()


def _computed_ebitda_series(ticker: str):
    """Annual EBITDA computed from SEC XBRL: operating income plus
    depreciation/amortization, matched by fiscal year end. Returns a
    KPI series dict or None. yfinance Normalized EBITDA is never
    used: it showed NFLX at $30.25B on $45.18B revenue (Dec 18,
    2026 screenshot), roughly double the computed $13.66B."""
    try:
        gaap, ok = _fc_companyfacts(ticker)
    except Exception:
        return None
    if not ok:
        return None

    def annual(concepts):
        for concept in concepts:
            pts = {}
            for r in _fc_rows(gaap, concept):
                if r["start"] and 330 <= (r["end"] - r["start"]).days <= 400:
                    pts[r["end"]] = r["val"]
            if len(pts) >= 3:
                return pts
        return {}

    op = annual(_FC_CONCEPTS["operating_income"])
    da = annual(_FC_CONCEPTS["da"])
    pts = [(e, op[e] + da[e]) for e in sorted(op) if e in da and da[e] >= 0]
    if len(pts) < 3:
        return None
    return {
        "label": "EBITDA (op inc + D&A)",
        "fmt": "money",
        "period": "annual",
        "points": [(str(e), v) for e, v in pts[-5:]],
        "source": "SEC EDGAR XBRL computed",
        "note": _concept_vintage_note(gaap, _FC_CONCEPTS["operating_income"] + _FC_CONCEPTS["da"]),
    }


def generic_kpi_series(ticker: str) -> list[dict]:
    """Generic fallback: largest income-statement + balance-sheet items
    (annual, yfinance), with EBITDA computed from SEC XBRL instead of
    the unreliable yfinance aggregate. Labelled as such in output."""
    data = fetch_financials(ticker)
    out = []
    seen: set[str] = set()
    # Share-count rows are not money items; yfinance also repeats some
    # rows under near-identical labels (depreciation x2 for DLO).
    # EBITDA rows are yfinance aggregates with no reliable definition
    # (Normalized EBITDA was ~2x true EBITDA for NFLX); the computed
    # SEC series below replaces them.
    skip = ("treasury", "shares", "ebitda")
    ebitda = _computed_ebitda_series(ticker)
    for frame, want in (
        (data.get("income"), 2 if ebitda else 3),
        (data.get("balance"), 3),
    ):
        if frame is None or frame.empty:
            continue
        frame = frame[~frame.index.duplicated(keep="first")]
        cols = sorted(frame.columns)[-5:]
        rows = []
        for idx in frame.index:
            label = str(idx)
            norm = re.sub(r"[^a-z0-9]", "", label.lower())
            if norm in seen or any(s in label.lower() for s in skip):
                continue
            seen.add(norm)  # dedupe while building, not after selection
            vals = pd.to_numeric(frame.loc[idx, cols], errors="coerce")
            if vals.notna().sum() < 4:
                continue
            rows.append((abs(float(vals.iloc[-1])), label, vals, norm))
        rows.sort(key=lambda r: r[0], reverse=True)
        for _, label, vals, norm in rows[:want]:
            seen.add(norm)
            pts = [(c.date(), float(v)) for c, v in zip(cols, vals) if pd.notna(v)]
            if len(pts) >= 3:
                out.append(
                    {
                        "label": label,
                        "fmt": "money",
                        "period": "annual",
                        "points": [(str(e), v) for e, v in pts],
                        "source": "yfinance financials",
                    }
                )
        if ebitda and frame is data.get("income"):
            out.append(ebitda)
    if ebitda and not any(s["label"] == ebitda["label"] for s in out):
        out.append(ebitda)
    return out[:6]


def _fetch_kpi_live(ticker: str) -> dict:
    """Resolve the curated KPI map against live SEC EDGAR data.
    Returns {'series', 'omitted', 'generic', 'partial', 'errors'}.
    Series points are (ISO date string, value) pairs; derived Q4
    points are listed in 'derived_points'. Any fetch/parse failure
    sets partial=True so the result is not cached as complete."""
    specs = KPI_MAP.get(ticker, [])
    series: list[dict] = []
    omitted: list[str] = []
    errors: list[str] = []
    partial = False
    if specs:
        cik = _ticker_to_cik(ticker)
        filings = []
        if cik:
            try:
                filings = _edgar_filings(ticker, limit=12)
            except Exception as e:
                partial = True
                errors.append(f"EDGAR filings list failed: {type(e).__name__}")
        else:
            partial = True
            errors.append("CIK lookup failed")
        points_by_spec: list[dict] = [{} for _ in specs]
        mda: dict[str, dict] = {"gross_bookings": {}, "trips": {}, "mapc": {}, "annual_trips": {}}
        rev_points: dict = {}
        # (start, end) -> (SBC expense total, filing date), newest
        # filing wins, for the SBC % of revenue derived series.
        sbc_expense: dict = {}
        want_sbc_pct = any("sbc_pct_revenue" in spec for spec in specs)
        for _form, _fdate, acc, doc in filings:
            try:
                html = _fetch_filing_html(cik, acc, doc)
                contexts = _xbrl_parse_contexts(html)
                facts = _xbrl_parse_facts(html, contexts)
            except Exception as e:
                partial = True
                errors.append(f"filing {acc} skipped: {type(e).__name__}")
                continue
            for i, spec in enumerate(specs):
                if "concepts" in spec:
                    _merge_filing_points(
                        points_by_spec[i],
                        facts,
                        [f"{c[0]}:{c[1]}" for c in spec["concepts"]],
                        spec.get("members", spec.get("member")),
                        combine=spec.get("combine"),
                        expected_unit=spec.get("unit", "USD"),
                    )
            if want_sbc_pct:
                for key, val in _sbc_expense_period_sums(facts).items():
                    sbc_expense.setdefault(key, (val, _fdate))
            if ticker == "UBER":
                try:
                    for k, pts in _parse_uber_mda(html).items():
                        for end, val in pts.items():
                            mda[k].setdefault(end, val)
                except Exception as e:
                    partial = True
                    errors.append(f"MD&A parse skipped: {type(e).__name__}")
                _merge_filing_points(rev_points, facts, ["us-gaap:Revenues"], None)
        if ticker == "UBER":
            trips = mda["trips"]
            by_year: dict = {}
            for end, v in trips.items():
                by_year.setdefault(end.year, {})[end.month] = v
            for year, total in mda.get("annual_trips", {}).items():
                q = by_year.get(year, {})
                if all(m in q for m in (3, 6, 9)):
                    q4 = total - (q[3] + q[6] + q[9])
                    if q4 > 0:
                        trips.setdefault(_dt.date(year, 12, 31), q4)
        for i, spec in enumerate(specs):
            label = spec["label"]
            if "companyfacts" in spec:
                tax, concept = spec["companyfacts"]
                try:
                    period, pts, note = _fetch_companyfacts_series(
                        ticker, tax, concept, unit=spec.get("unit", "USD")
                    )
                except Exception as e:
                    period, pts, note = "quarterly", [], ""
                    partial = True
                    errors.append(f"company facts {concept} failed: {type(e).__name__}")
                if len(pts) >= 3:
                    series.append(
                        {
                            "label": label,
                            "fmt": spec["fmt"],
                            "period": period,
                            "points": [(str(e), v) for e, v in pts],
                            "derived_points": [],
                            "source": spec["source"],
                            "note": note,
                        }
                    )
                else:
                    omitted.append(f"{label}, no {tax}:{concept} series in company facts")
                continue
            if "mda" in spec:
                pts = sorted(mda.get(spec["mda"], {}).items())
                if len(pts) >= 4:
                    series.append(
                        {
                            "label": label,
                            "fmt": spec["fmt"],
                            "period": "quarterly",
                            "points": [(str(e), v) for e, v in pts[-12:]],
                            "derived_points": [],
                            "source": spec["source"],
                        }
                    )
                else:
                    omitted.append(f"{label}, not XBRL-tagged; MD&A table parse found no data")
                continue
            if "take_rate" in spec:
                num = _assemble_series(rev_points)
                den_map = dict(sorted(mda.get(spec["take_rate"]["den_mda"], {}).items()))
                ratio = []
                if num is not None and num[0] == "quarterly":
                    # Quarterly revenue only: an annual/instant revenue
                    # series matched to quarterly bookings would
                    # manufacture a ~100% 'take rate'.
                    _label, num_pts, _derived = num
                    ratio = [
                        (e, v / den_map[e] * 100)
                        for e, v in num_pts
                        if e in den_map and den_map[e] > 0 and 0 < v / den_map[e] * 100 <= 100
                    ]
                if len(ratio) >= 4:
                    series.append(
                        {
                            "label": label,
                            "fmt": "pct",
                            "period": "quarterly",
                            "points": [(str(e), v) for e, v in ratio[-12:]],
                            "derived_points": [],
                            "source": spec["source"],
                        }
                    )
                else:
                    omitted.append(f"{label}, no quarterly revenue / gross bookings overlap")
                continue
            if "sbc_pct_revenue" in spec:
                gaap, ok = _fc_companyfacts(ticker)
                _concept, rev_pts = (
                    _fc_pick_series(gaap, _FC_CONCEPTS["revenue"], "quarterly")
                    if ok
                    else (None, [])
                )
                if not ok:
                    partial = True
                    errors.append("company facts revenue failed for SBC % of revenue")
                sbc_rows = [
                    {"start": start, "end": end, "val": val, "filed": filed}
                    for (start, end), (val, filed) in sbc_expense.items()
                ]
                ratio, derived_ends = _sbc_pct_revenue_series(sbc_rows, rev_pts)
                if len(ratio) >= 4:
                    shown = ratio[-12:]
                    series.append(
                        {
                            "label": label,
                            "fmt": "pct",
                            "period": "quarterly",
                            "points": [(str(e), v) for e, v in shown],
                            "derived_points": [str(e) for e, _v in shown if e in derived_ends],
                            "source": spec["source"],
                        }
                    )
                else:
                    omitted.append(f"{label}, no quarterly SBC expense / revenue overlap")
                continue
            assembled = _assemble_series(points_by_spec[i])
            if assembled is not None:
                period, pts, derived_ends = assembled
                series.append(
                    {
                        "label": label,
                        "fmt": spec["fmt"],
                        "period": period,
                        "points": [(str(e), v) for e, v in pts],
                        "derived_points": [str(e) for e in sorted(derived_ends)],
                        "source": spec["source"],
                    }
                )
            else:
                omitted.append(f"{label}, no XBRL series found in periodic filings")
    generic = False
    if not series:
        series = generic_kpi_series(ticker)
        generic = True
        for entry in series:
            entry.setdefault("derived_points", [])
        if not series:
            omitted.append("generic fallback, no yfinance financials returned")
            partial = True
    return {
        "series": series[:6],
        "omitted": omitted,
        "generic": generic,
        "partial": partial,
        "errors": errors,
    }


def _valid_kpi_data(data) -> bool:
    if not isinstance(data, dict) or not isinstance(data.get("series"), list):
        return False
    for entry in data["series"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("points"), list):
            return False
        if not entry["points"]:
            return False
        for pt in entry["points"]:
            if not (isinstance(pt, (list, tuple)) and len(pt) == 2):
                return False
            try:
                _dt.date.fromisoformat(str(pt[0])[:10])
            except ValueError:
                return False
            if _fnum(pt[1]) is None:
                return False
    return True


def fetch_kpi(ticker: str) -> dict:
    """KPI data for a ticker, disk-cached in kpi_cache/<TICKER>.json.
    Complete successes cache 24h; partial/empty results cache only
    for a short negative TTL and carry partial=True. Writes are
    atomic; cache reads validate schema, ticker, timestamp, shape."""
    ticker = ticker.upper()
    if not _valid_ticker(ticker):
        return {
            "series": [],
            "omitted": [f"invalid ticker {ticker!r}"],
            "generic": False,
            "partial": True,
            "errors": ["invalid ticker"],
        }
    cache_path = KPI_CACHE_DIR / f"{ticker}.json"
    cached = _load_cache(cache_path, ticker, KPI_CACHE_TTL_SECONDS, _valid_kpi_data)
    if cached is not None:
        return cached
    data = _fetch_kpi_live(ticker)
    complete = not data.get("partial") and bool(data.get("series"))
    _save_cache(cache_path, ticker, data, complete, KPI_CACHE_TTL_SECONDS)
    return data


_BLOCKS = " ▁▂▃▄▅▆▇█"


def grid_downscale(img, cols: int, rows: int):
    """Peak-weighted downscale to a half-cell grid: each output
    pixel mixes 0.75 peak brightness in its block with the mean, so
    thin bright lines survive instead of averaging into background."""
    import numpy as _np
    from PIL import Image as _Image

    arr = _np.asarray(img.convert("RGB"), dtype=_np.float32)
    h, w = arr.shape[:2]
    out_h, out_w = max(1, rows * 2), max(1, cols)
    if h <= out_h and w <= out_w:
        return img
    # Pad to divisible blocks.
    bh = math.ceil(h / out_h)
    bw = math.ceil(w / out_w)
    pad_h, pad_w = bh * out_h - h, bw * out_w - w
    arr = _np.pad(arr, ((0, pad_h), (0, pad_w), (0, 0)))
    blocks = arr.reshape(out_h, bh, out_w, bw, 3)
    mean = blocks.mean(axis=(1, 3))
    # Peak pixel per block via max brightness selection.
    flat = blocks.reshape(out_h, bh * bw, out_w, 3)
    brightest = flat.sum(axis=3).argmax(axis=1)
    peak = _np.take_along_axis(flat, brightest[:, None, :, None], axis=1)[:, 0]
    mixed = 0.75 * peak + 0.25 * mean
    return _Image.fromarray(mixed.clip(0, 255).astype("uint8"))


def _text_panel(title: str, pts: list, fmt_fn, width: int = 94, rows: int = 6) -> list[str]:
    """Native terminal panel: title, latest, bar chart in block
    characters, max/min scale, date range. Legible at any terminal
    size because it is text, not a downscaled image."""
    pts = [(d, float(v)) for d, v in pts if v is not None and math.isfinite(float(v))]
    if not pts:
        return []
    vals = [v for _, v in pts]
    lo, hi = min(vals), max(vals)
    latest = vals[-1]
    head = f"{title}  {fmt_fn(latest)}"
    scale = f"max {fmt_fn(hi)}  min {fmt_fn(lo)}"
    lines = [
        head[:width].ljust(width - len(scale)) + scale
        if len(head) + len(scale) < width
        else head[:width]
    ]
    # Downsample to at most width-2 bars by taking last in bucket.
    max_bars = width - 2
    if len(vals) > max_bars:
        step = len(vals) / max_bars
        vals = [vals[min(len(vals) - 1, int(i * step))] for i in range(max_bars)]
    span = (hi - lo) or 1.0
    # Baseline at min(0, lo) so negative series read correctly.
    base = min(0.0, lo)
    top = max(0.0, hi)
    span = (top - base) or 1.0
    levels = rows * 8
    heights = [max(1, round((v - base) / span * levels)) if v != base else 1 for v in vals]
    bar_w = max(1, (width - 2) // max(1, len(heights)))
    for r in range(rows, 0, -1):
        row = []
        for h in heights:
            cell = h - (r - 1) * 8
            ch = _BLOCKS[8] if cell >= 8 else _BLOCKS[max(0, cell)]
            row.append(ch * bar_w)
        lines.append("".join(row))
    dates = f"{pts[0][0]} to {pts[-1][0]}  ({len(pts)} pts)"
    lines.append(dates)
    return [ln[:width].ljust(width) for ln in lines]


def _panel_grid(panels: list[list[str]], cols: int = 2, gap: int = 4) -> list[str]:
    """Lay text panels side by side, padding to equal height."""
    out = []
    for i in range(0, len(panels), cols):
        chunk = panels[i : i + cols]
        height = max(len(p) for p in chunk)
        width = max(len(ln) for p in chunk for ln in p)
        chunk = [p + [" " * width] * (height - len(p)) for p in chunk]
        for r in range(height):
            out.append((" " * gap).join(p[r].ljust(width) for p in chunk).rstrip())
        out.append("")
    return out


def kpi_text_panels(series: list[dict], fc_data: dict, tab: str, width: int = 94) -> list[str]:
    """All KPI tab panels as native text: fiscal cards first, then
    company KPIs split by format like the PNG screen."""
    panels = []
    s = {}
    if fc_data:
        s = {n: [(p[0], p[1]) for p in pts] for n, pts in fc_data.get("series", {}).items()}
    money = lambda v: _fmt_compact(v, money=True)  # noqa: E731
    if tab == "fundamentals":
        for key, title, fn in (
            ("revenue", "Revenue (quarterly)", money),
            ("eps", "Diluted EPS (quarterly)", lambda v: f"${v:.2f}"),
            ("ocf", "Operating cash flow (quarterly)", money),
            ("shares_diluted", "Diluted shares", lambda v: _fmt_compact(v)),
        ):
            if len(s.get(key, [])) >= 4:
                panels.append(_text_panel(title, s[key][-20:], fn, width=width))
        # Adj FCF quarterly: OCF - capex - SBC (- insurance build).
        capex, sbc = dict(s.get("capex", [])), dict(s.get("sbc", []))
        ins = dict(s.get("insurance_reserve_build", []))
        fcf = [
            (e, v - capex[e] - sbc[e] - ins.get(e, 0.0))
            for e, v in s.get("ocf", [])
            if e in capex and e in sbc and (not ins or e in ins)
        ]
        if len(fcf) >= 4:
            panels.append(_text_panel("Adj FCF (quarterly)", fcf[-20:], money, width=width))
        rev = dict(s.get("revenue", []))
        for key, title in (
            ("gross_profit", "Gross margin"),
            ("operating_income", "Operating margin"),
            ("net_income", "Net margin"),
        ):
            mp = [(e, v / rev[e] * 100) for e, v in s.get(key, []) if rev.get(e)]
            if len(mp) >= 4:
                panels.append(_text_panel(title, mp[-20:], lambda v: f"{v:.1f}%", width=width))
    else:
        if fc_data:
            val = _fc_valuation_series(fc_data)
            for key, title, fn in (
                ("pe", "P/E trailing", lambda v: f"{v:.1f}x"),
                ("ps", "Price / sales TTM", lambda v: f"{v:.1f}x"),
                ("pb", "Price / book", lambda v: f"{v:.1f}x"),
                ("ev_ebitda", "EV/EBITDA TTM", lambda v: f"{v:.1f}x"),
                ("ev_ebit", "EV/EBIT TTM", lambda v: f"{v:.1f}x"),
                ("adj_fcf_yield", "Adj FCF yield", lambda v: f"{v:.1f}%"),
                ("div_yield", "Dividend yield", lambda v: f"{v:.2f}%"),
            ):
                if len(val.get(key, [])) >= 4:
                    panels.append(_text_panel(title, val[key][-40:], fn, width=width))
    want_money = tab == "fundamentals"
    sel = [x for x in series if (x["fmt"] == "money") == want_money] or list(series)
    for x in sel:
        pts = [(_dt.date.fromisoformat(str(e)[:10]), v) for e, v in x["points"]]
        panels.append(
            _text_panel(x["label"], pts, lambda v, f=x["fmt"]: _fmt_kpi_value(v, f), width=width)
        )
    panels = [p for p in panels if p]
    return _panel_grid(panels, cols=2)


@_render_locked
def render_kpi_chart(
    ticker: str, series_list: list[dict], out_path: Path, tui: bool = False
) -> Path:
    """One PNG, one small chart per KPI (max 6), plotted against
    actual period-end dates with breaks where quarters are missing
    (irregular points are never spaced equally)."""
    import matplotlib.pyplot as plt
    from matplotlib.ticker import FuncFormatter

    _mpl_style()
    n = len(series_list)
    cols = 2 if n > 1 else 1
    rows = (n + cols - 1) // cols
    fig, axes = plt.subplots(
        rows, cols, figsize=(13, 3.4 * rows + 0.3) if tui else (14, 3.6 * rows + 0.8), dpi=110
    )
    axes = [axes] if n == 1 else list(axes.flat)
    for ax, s in zip(axes, series_list):
        pts = [(_dt.date.fromisoformat(str(e)[:10]), float(v)) for e, v in s["points"]]
        xs = [e for e, _ in pts]
        ys = [v for _, v in pts]
        if len(pts) > 2:
            gaps = sorted((pts[i + 1][0] - pts[i][0]).days for i in range(len(pts) - 1))
            median_gap = gaps[len(gaps) // 2] or 90
            plot_x, plot_y = [], []
            for i, (e, v) in enumerate(pts):
                if i and (e - pts[i - 1][0]).days > max(1.8 * median_gap, median_gap + 45):
                    plot_x.append(e - _dt.timedelta(days=1))
                    plot_y.append(float("nan"))
                plot_x.append(e)
                plot_y.append(v)
        else:
            plot_x, plot_y = xs, ys
        color = BLUE if s["fmt"] == "money" else GREEN if s["fmt"] == "count" else YELLOW
        if tui and len(pts) <= 10:
            # Half-cell panels: thick bars read at terminal size,
            # thin lines collapse into pixel blocks (NFLX KPI
            # screenshot, Dec 18, 2026). Annual/quarterly KPI
            # series are bar data anyway.
            gaps = sorted((pts[i + 1][0] - pts[i][0]).days for i in range(len(pts) - 1))
            width = max(20, (gaps[len(gaps) // 2] if gaps else 90) * 0.62)
            ax.bar(xs, ys, color=[color if v >= 0 else RED for v in ys], width=width)
            ax.axhline(0, color=GRAY, linewidth=1)
        else:
            ax.plot(
                plot_x,
                plot_y,
                color=color,
                marker="o",
                markersize=6 if tui else 4,
                linewidth=3.4 if tui else 1.5,
            )
        yoy = _kpi_yoy(pts, s["period"])
        title = f"{s['label']}, {_fmt_kpi_value(ys[-1], s['fmt'])}"
        title += f"  ({yoy:+.1f}% YoY)" if yoy is not None else "  (YoY n/a)"
        if str(pts[-1][0]) in (s.get("derived_points") or []):
            title += "  (latest derived Q4)"
        ax.grid(True)
        if tui:
            # Half-cell resolution cannot carry baked text in a
            # multi-panel grid (verified by downscale simulation):
            # strip it; the native caption lists every panel in
            # order with latest value, YoY and range.
            ax.set_xticks([])
            ax.set_yticks([])
        else:
            ax.set_title(title, color=YELLOW, loc="left", fontsize=10)
            step = max(1, len(pts) // 6)
            ax.set_xticks(xs[::step])
            ax.set_xticklabels([_kpi_period_label(e, s["period"]) for e in xs[::step]], fontsize=7)
            ax.tick_params(axis="y", labelsize=8)
        ax.yaxis.set_major_formatter(
            FuncFormatter(lambda v, _, fmt=s["fmt"]: _fmt_kpi_value(v, fmt))
        )
    for ax in axes[len(series_list) :]:
        ax.axis("off")
    if not tui:
        fig.suptitle(
            f"{ticker} KPI  --  company-specific metrics",
            color=YELLOW,
            fontsize=12,
            x=0.02,
            ha="left",
        )
    fig.tight_layout(rect=[0, 0, 1, 0.96] if not tui else [0, 0, 1, 1])
    fig.savefig(out_path, facecolor="black")
    plt.close(fig)
    return out_path


# ---------------------------------------------------------------- FC
# Qualterm chart cards: drawdown from all-time high, historical
# trailing P/E (+ current forward P/E), P/S, P/B, EV/EBITDA, quarterly
# revenue / EPS / FCF bars with YoY labels, margin lines, share count,
# dividend yield, book value per share. One PNG, 3x4 grid of cards,
# each card titled with its latest value + change, Qualterm layout
# (title, big latest value, clean axes, y-grid only) on the Bloomberg
# palette.
#
# Data, free only, never invented, a chart with no data is omitted and
# listed as omitted:
#  - Price: yfinance full history, split-adjusted close (not dividend
#    adjusted). Drawdown is vs the running all-time closing high.
#  - Fundamentals: SEC EDGAR company facts API (standard taxonomy).
#    Quarterly values are reported quarters where tagged, else derived
#    from cumulative YTD chains (Q4 = FY - 9M, cash-flow quarters the
#    same way); EPS and share counts are never derived by differencing.
#    Valuation history aligns price (actual last trading day of each
#    month) with fundamentals by filing date, so no multiple uses a
#    filing that did not exist yet, and inputs older than ~200 days
#    are dropped rather than carried forward. Shares = diluted
#    weighted-average shares, so P/S, P/B and EV are approximations.
#  - Forward P/E: current value only (yfinance info). No free source
#    carries historical forward estimates, so no history is drawn.
#  - Banks (classified by SEC SIC / industry, with a labelled
#    heuristic only when neither is available): EV/EBITDA and FCF
#    are not meaningful, so book/tangible book per share and ROE
#    take those slots.

FC_CACHE_TTL_SECONDS = 24 * 3600

_FC_CONCEPTS = {
    # Revenue candidates in priority order; the first whose latest
    # period end is current wins (AXP total revenue is
    # RevenuesNetOfInterestExpense; META's Revenues went stale in 2018
    # when it switched to the contract-revenue concept; COF Revenues is
    # total net revenue while its contract revenue is noninterest only).
    "revenue": [
        "RevenuesNetOfInterestExpense",
        "Revenues",
        "RevenueFromContractWithCustomerExcludingAssessedTax",
    ],
    "net_income": ["NetIncomeLoss"],
    "eps": ["EarningsPerShareDiluted"],
    "gross_profit": ["GrossProfit"],
    "cost_of_revenue": ["CostOfRevenue"],
    "operating_income": ["OperatingIncomeLoss"],
    "shares_diluted": ["WeightedAverageNumberOfDilutedSharesOutstanding"],
    "equity": ["StockholdersEquity"],
    "goodwill": ["Goodwill"],
    "intangibles": ["IntangibleAssetsNetExcludingGoodwill"],
    "ocf": ["NetCashProvidedByUsedInOperatingActivities"],
    "capex": [
        "PaymentsToAcquirePropertyPlantAndEquipment",
        "PaymentsToAcquireProductiveAssets",
    ],
    "cash": ["CashAndCashEquivalentsAtCarryingValue"],
    "debt_noncurrent": ["LongTermDebtNoncurrent"],
    "debt_current": ["LongTermDebtCurrent", "DebtCurrent"],
    "st_borrowings": ["ShortTermBorrowings", "OtherShortTermBorrowings"],
    "lease_op_current": ["OperatingLeaseLiabilityCurrent"],
    "lease_fin_current": ["FinanceLeaseLiabilityCurrent"],
    "lease_op_noncurrent": ["OperatingLeaseLiabilityNoncurrent"],
    "lease_fin_noncurrent": ["FinanceLeaseLiabilityNoncurrent"],
    "preferred": ["PreferredStockValue", "PreferredStockCarryingValue"],
    "minority": ["MinorityInterest"],
    "st_investments": [
        "ShortTermInvestments",
        # NVDA switched its current marketable-securities tag to
        # DebtSecuritiesCurrent from the quarter ended 2026-01-25;
        # without it the series froze at 2025-10-26 and EV/EBITDA
        # was omitted as stale (verified live Dec 11, 2026).
        "DebtSecuritiesCurrent",
        "AvailableForSaleSecuritiesCurrent",
        "MarketableSecuritiesCurrent",
    ],
    "da": ["DepreciationDepletionAndAmortization", "DepreciationAmortizationAndAccretionNet"],
    "sbc": ["ShareBasedCompensation"],
    "tax": ["IncomeTaxExpenseBenefit"],
    "pretax": [
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
    ],
    "impairment": [
        "AssetImpairmentCharges",
        "GoodwillImpairmentLoss",
        "ImpairmentOfIntangibleAssetsFinitelived",
    ],
    "restructuring": ["RestructuringCharges"],
    "other_nonoperating": ["OtherNonoperatingIncomeExpense"],
}


def _fc_companyfacts(ticker: str):
    """(us-gaap facts dict, ok). ok=False on fetch failure so callers
    can mark the result partial instead of caching an empty success."""
    cik = _ticker_to_cik(ticker)
    if not cik:
        return {}, False
    try:
        data = _sec_fetch_json(
            f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json", timeout=30
        )
        gaap = data.get("facts", {}).get("us-gaap", {})
        return (gaap, True) if isinstance(gaap, dict) and gaap else ({}, False)
    except Exception:
        return {}, False


# Uber cash-flow statement line for the build in insurance
# reserves. Extension concept, so company facts does not serve it;
# read from filing inline XBRL like the Insurance reserves KPI.
# Verified live Dec 18, 2026: FY2025 $2.660B (10-K filed
# 2026-02-13), 9M 2025 $2.079B, 9M 2026 $1.253B (10-Q filed
# 2026-11-04), TTM through Q3 2026 $1.834B.
_UBER_INSURANCE_BUILD_CONCEPT = "uber:IncreaseDecreaseInInsuranceReserve"


def _fetch_uber_insurance_build():
    """Quarterly insurance reserve build [(end, value, filed)] for
    UBER, plus a partial flag. The filing tag is cumulative (Q1,
    H1, 9M in 10-Qs, annual in 10-Ks), so quarters come from
    differencing YTD chains sharing a fiscal-year start, the same
    _fc_quarterly derivation as company-facts cash-flow lines.
    Earliest filing wins per period (point-in-time, matching
    _fc_rows): a comparative re-filed a year later must not move
    the date the value became knowable. Fetch failures set partial
    so the result is not cached as complete; no tag found returns
    an empty series and the caller keeps the overstated-yield
    warning instead of deducting an invented number."""
    try:
        cik = _ticker_to_cik("UBER")
        if not cik:
            return [], True
        filings = _edgar_filings("UBER", limit=12)
    except Exception:
        return [], True
    merged: dict = {}
    partial = False
    for _form, fdate, acc, doc in reversed(filings):  # oldest first
        try:
            html = _fetch_filing_html(cik, acc, doc)
            facts = _xbrl_parse_facts(html)
        except Exception:
            partial = True
            continue
        for key, val_filed in _cumulative_rows_from_facts(
            facts, _UBER_INSURANCE_BUILD_CONCEPT, fdate
        ).items():
            merged.setdefault(key, val_filed)
    rows = [
        {"start": start, "end": end, "val": val, "filed": filed}
        for (start, end), (val, filed) in merged.items()
    ]
    return _fc_quarterly(rows), partial


_FC_EXPECTED_UNITS = {
    "EarningsPerShareDiluted": "USD/shares",
    "EarningsPerShareBasic": "USD/shares",
    "WeightedAverageNumberOfDilutedSharesOutstanding": "shares",
    "WeightedAverageNumberOfSharesOutstandingBasic": "shares",
}


def _fc_expected_unit(concept: str) -> str:
    if concept in _FC_EXPECTED_UNITS:
        return _FC_EXPECTED_UNITS[concept]
    if "PerShare" in concept:
        return "USD/shares"
    if "SharesOutstanding" in concept or concept.endswith("SharesIssued"):
        return "shares"
    return "USD"


def _fc_rows(gaap: dict, concept: str) -> list[dict]:
    """Facts for a concept in its expected unit only (USD, USD/shares
    for EPS, shares for share counts); a concept tagged only in other
    units yields no series rather than a wrong-scale one. Deduped by
    (start, end) keeping the EARLIEST filed value.

    Earliest, not latest: a quarter reappears as a comparative in
    the same quarter a year later, so the latest filing date is
    ~12 months after the period end. Valuation aligns by filing
    date with a ~200-day staleness limit, so a latest-filed point
    only became usable after it was already stale -- NVDA P/E, P/S,
    P/B and EV/EBITDA collapsed to 1/1/4/0 monthly points (Dec 11,
    2026 pilot). The earliest filing is when the value first became
    knowable, which is also the point-in-time value (later
    restatements/comparatives do not rewrite history). Equal-filed
    conflicts for the same period are omitted, not guessed."""
    entry = gaap.get(concept)
    if not entry:
        return []
    rows = entry.get("units", {}).get(_fc_expected_unit(concept), [])
    best: dict = {}
    conflicts: set = set()
    for v in rows:
        try:
            end = _dt.date.fromisoformat(str(v.get("end"))[:10])
            val = float(v["val"])
            start = _dt.date.fromisoformat(str(v["start"])[:10]) if v.get("start") else None
        except Exception:
            continue
        if not math.isfinite(val):
            continue
        key = (start, end)
        filed = str(v.get("filed", ""))
        cur = best.get(key)
        if cur is None or filed < cur["filed"]:
            best[key] = {"start": start, "end": end, "val": val, "filed": filed}
            conflicts.discard(key)
        elif filed == cur["filed"] and val != cur["val"]:
            conflicts.add(key)
    for key in conflicts:
        best.pop(key, None)
    return sorted(best.values(), key=lambda r: (r["end"], r["start"] or r["end"]))


def _fc_quarterly(rows: list[dict], derive: bool = True) -> list[tuple]:
    """Quarterly [(end, value, filed_date|None)]: reported quarters
    (80-100 days, shared _dur_class) plus, when derive, quarters from
    differencing cumulative YTD chains sharing a fiscal-year start.
    EPS/share counts pass derive=False (ratios/averages do not
    difference). Derived points carry the later filing date."""
    quarters: dict = {}
    chains: dict = {}
    for r in rows:
        if r["start"] is None:
            continue
        if _dur_class(r["start"], r["end"]) == "qtr":
            quarters[r["end"]] = (r["val"], r["filed"])
        chains.setdefault(r["start"], []).append(r)
    if derive:
        for chain in chains.values():
            chain.sort(key=lambda r: r["end"])
            for prev, cur in zip(chain, chain[1:]):
                gap = (cur["end"] - prev["end"]).days
                if 80 <= gap <= 100:
                    quarters.setdefault(cur["end"], (cur["val"] - prev["val"], cur["filed"]))
    out = []
    for end in sorted(quarters):
        val, filed = quarters[end]
        try:
            filed_d = _dt.date.fromisoformat(str(filed)[:10]) if filed else None
        except ValueError:
            filed_d = None
        out.append((end, val, filed_d))
    return out


def _fc_instant(rows: list[dict]) -> list[tuple]:
    """Instant [(end, value, filed_date|None)] balance-sheet points,
    quarter-ish spacing (stray comparatives <60d from the previous
    kept point replace it, newest wins)."""
    pts = []
    for r in rows:
        if r["start"] is not None:
            continue
        try:
            filed_d = _dt.date.fromisoformat(str(r["filed"])[:10]) if r["filed"] else None
        except ValueError:
            filed_d = None
        pts.append((r["end"], r["val"], filed_d))
    pts.sort()
    kept: list[tuple] = []
    for pt in pts:
        if kept and (pt[0] - kept[-1][0]).days < 60:
            kept[-1] = pt
        else:
            kept.append(pt)
    return kept


def _fc_pick_series(gaap: dict, concepts: list[str], kind: str):
    """Pick the freshest concept (priority order breaks same-quarter
    ties within 45 days) and splice older history from the other
    candidates before the chosen series starts, labelling the switch.
    Returns (concept_label, [(end, value, filed), ...])."""
    candidates = []
    for concept in concepts:
        rows = _fc_rows(gaap, concept)
        if kind == "quarterly":
            derive = concept not in (
                "WeightedAverageNumberOfDilutedSharesOutstanding",
                "EarningsPerShareDiluted",
                "EarningsPerShareBasic",
            )
            pts = _fc_quarterly(rows, derive=derive)
        else:
            pts = _fc_instant(rows)
        if len(pts) >= 4:
            candidates.append((concept, pts))
    if not candidates:
        return None, []
    freshest = max(pts[-1][0] for _, pts in candidates)
    chosen = next(
        (c for c in candidates if (freshest - c[1][-1][0]).days <= 45),
        max(candidates, key=lambda c: c[1][-1][0]),
    )
    concept, pts = chosen
    label = concept
    if len(candidates) > 1:
        merged = {e: (v, f) for e, v, f in pts}
        spliced_from = []
        for other_concept, other_pts in candidates:
            if other_concept == concept:
                continue
            added = False
            for e, v, f in other_pts:
                if e < pts[0][0] and e not in merged:
                    merged[e] = (v, f)
                    added = True
            if added:
                spliced_from.append(other_concept)
        if spliced_from:
            pts = [(e, v, f) for e, (v, f) in sorted(merged.items())]
            label = f"{concept} (+{', '.join(spliced_from)} before {chosen[1][0][0]})"
    return label, pts


def _fc_ttm(pts: list[tuple]) -> list[tuple]:
    """TTM [(end, sum, filed)] at each quarter end. Every adjacent
    gap must be 60-120 days and the total span 240-330, so irregular
    or overlapping points cannot pass as a TTM. Filed is the latest
    component filing date (when the TTM became knowable)."""
    out = []
    norm = [(p[0], p[1], p[2] if len(p) > 2 else None) for p in pts]
    for i in range(3, len(norm)):
        window = norm[i - 3 : i + 1]
        gaps = [(window[j + 1][0] - window[j][0]).days for j in range(3)]
        span = (window[-1][0] - window[0][0]).days
        if all(60 <= g <= 120 for g in gaps) and 240 <= span <= 330:
            filed = max((f for _e, _v, f in window if f), default=None)
            out.append((window[-1][0], sum(v for _e, v, _f in window), filed))
    return out


def _fc_asof_pt(pts: list[tuple], when: _dt.date, max_age_days: int = 200, by_filed: bool = False):
    """Latest (end, value) usable at `when`, or None. Inputs older
    than max_age_days (period end to `when`) are stale and dropped.
    With by_filed, a point counts only once its filing date has
    passed (no lookahead); points without a filing date are then
    unusable."""
    best = None
    for p in pts:
        end, val = p[0], p[1]
        filed = p[2] if len(p) > 2 else None
        if by_filed:
            if filed is None or filed > when:
                continue
        elif end > when:
            continue
        if (when - end).days > max_age_days:
            continue
        if best is None or end > best[0]:
            best = (end, val)
    return best


def _fc_asof(pts: list[tuple], when: _dt.date, max_age_days: int = 200, by_filed: bool = False):
    pt = _fc_asof_pt(pts, when, max_age_days, by_filed)
    return pt[1] if pt else None


_FC_INSTANT_NAMES = {
    "equity",
    "goodwill",
    "intangibles",
    "cash",
    "debt_noncurrent",
    "debt_current",
    "st_borrowings",
    "lease_op_current",
    "lease_fin_current",
    "lease_op_noncurrent",
    "lease_fin_noncurrent",
    "preferred",
    "minority",
    "st_investments",
}


def _valid_fc_data(data) -> bool:
    if not isinstance(data, dict) or not isinstance(data.get("series"), dict):
        return False
    for pts in data["series"].values():
        if not isinstance(pts, list):
            return False
        for pt in pts:
            if not (isinstance(pt, (list, tuple)) and len(pt) == 3):
                return False
            try:
                _dt.date.fromisoformat(str(pt[0])[:10])
                if pt[2]:
                    _dt.date.fromisoformat(str(pt[2])[:10])
            except ValueError:
                return False
            if _fnum(pt[1]) is None:
                return False
    return True


def _split_factor_after(splits: list, when) -> float:
    """Cumulative split ratio for splits after `when` (a date)."""
    factor = 1.0
    for split_date, ratio in splits:
        if when is None or split_date > when:
            factor *= ratio
    return factor


def _normalize_share_units(pts: list[tuple]) -> tuple[list[tuple], int]:
    """Rescale share-count points tagged in thousands (or millions)
    instead of units. Some early filings tag diluted shares in
    thousands (NVDA 2009-2011: 21,692,280 where neighbours are
    ~22B split-adjusted), which produced a '+105467% vs 2010'
    subtitle. A point is rescaled only when it sits within a
    factor of 2.5 of exactly 1/1000 (or 1000x) of the median of
    its nearest neighbours -- a unit error, not real issuance.
    Returns (points, n_rescaled); the caller labels the rescale."""
    if len(pts) < 5:
        return pts, 0
    out = []
    rescaled = 0
    all_vals = sorted(v for _e, v, _f in pts if v > 0)
    global_median = all_vals[len(all_vals) // 2] if all_vals else 0
    for i, (end, val, filed) in enumerate(pts):
        neighbours = sorted(
            v for j, (_e, v, _f) in enumerate(pts) if j != i and abs(j - i) <= 6 and v > 0
        )
        # Local median first; global median as fallback for points
        # inside a cluster of unit errors (their neighbours are
        # mostly wrong-scale too, so the local median is wrong).
        medians = []
        if len(neighbours) >= 4:
            medians.append(neighbours[len(neighbours) // 2])
        if global_median > 0:
            medians.append(global_median)
        new_val = val
        if val > 0 and medians:
            # A point that already agrees with either median scale
            # is never rescaled: inside a cluster of thousands-
            # tagged points, the local median is itself wrong-scale
            # and would otherwise divide a correct point by 1000.
            if not any(0.4 <= val / median <= 2.5 for median in medians if median > 0):
                for median in medians:
                    ratio = val / median if median > 0 else 0
                    if 0.0004 <= ratio <= 0.0025 and 0.4 <= val * 1000 / median <= 2.5:
                        new_val = val * 1000
                        break
                    if 400 <= ratio <= 2500 and 0.4 <= val / 1000 / median <= 2.5:
                        new_val = val / 1000
                        break
        if new_val != val:
            rescaled += 1
        out.append((end, new_val, filed))
    return out, rescaled


def _shares_change_note(pts: list[tuple]) -> str:
    """' (+x.x% vs YYYY)' for the shares card, measured against the
    point closest to 10 years before the latest (split-adjusted
    series), or '' when no sane base exists. A change beyond
    +/-500% means the base is a unit/split artefact, not issuance,
    so the percentage is omitted rather than printed absurd."""
    if len(pts) < 2:
        return ""
    last_end, last_val = pts[-1][0], pts[-1][1]
    if last_val <= 0:
        return ""
    target = last_end - _dt.timedelta(days=365 * 10)
    base = min(pts[:-1], key=lambda p: abs((p[0] - target).days))
    if abs((base[0] - target).days) > 365 or base[1] <= 0:
        return ""
    pct = (last_val / base[1] - 1) * 100
    if not math.isfinite(pct) or abs(pct) > 500:
        return ""
    return f"  ({pct:+.1f}% vs {base[0].year})"


def fetch_fiscal(ticker: str) -> dict:
    """All FC inputs, disk-cached in kpi_cache/<TICKER>-fc.json
    (price/info/dividends refetched). Series points are
    (end, value, filed_date|None). Complete successes cache 24h;
    partial/empty results get only a short negative TTL. Cache
    reads validate schema, ticker, timestamp and shape; writes are
    atomic."""
    ticker = ticker.upper()
    if not _valid_ticker(ticker):
        return {
            "ticker": ticker,
            "series": {},
            "concepts": {},
            "price": pd.DataFrame(),
            "price_source": "none (invalid ticker)",
            "info": {},
            "dividends": [],
            "sec_info": {},
            "partial": True,
            "shares_note": None,
        }
    cache_path = KPI_CACHE_DIR / f"{ticker}-fc.json"
    fundamentals = _load_cache(cache_path, ticker, FC_CACHE_TTL_SECONDS, _valid_fc_data)
    partial = False
    if fundamentals is None:
        gaap, ok = _fc_companyfacts(ticker)
        partial = not ok
        fundamentals = {"concepts": {}, "series": {}}
        for name, concepts in _FC_CONCEPTS.items():
            kind = "instant" if name in _FC_INSTANT_NAMES else "quarterly"
            concept, pts = _fc_pick_series(gaap, concepts, kind)
            if concept:
                fundamentals["concepts"][name] = concept
                fundamentals["series"][name] = [
                    [str(e), v, str(f) if f else None] for e, v, f in pts
                ]
        if ticker == "UBER":
            # Extension concept, not in company facts: adj FCF
            # deducts the insurance reserve build on top of SBC.
            ins_pts, ins_partial = _fetch_uber_insurance_build()
            partial = partial or ins_partial
            if ins_pts:
                fundamentals["concepts"]["insurance_reserve_build"] = _UBER_INSURANCE_BUILD_CONCEPT
                fundamentals["series"]["insurance_reserve_build"] = [
                    [str(e), v, str(f) if f else None] for e, v, f in ins_pts
                ]
        if not fundamentals["series"]:
            partial = True
        _save_cache(cache_path, ticker, fundamentals, not partial, FC_CACHE_TTL_SECONDS)
    else:
        partial = not fundamentals.get("series")
    series = {
        name: [
            (_dt.date.fromisoformat(e), float(v), _dt.date.fromisoformat(f) if f else None)
            for e, v, f in pts
        ]
        for name, pts in fundamentals.get("series", {}).items()
    }
    ysym = _normalize_ticker(ticker, "yahoo")
    splits = []
    if yf is not None:
        try:
            sp = yf.Ticker(ysym).splits
            if sp is not None and not sp.empty:
                splits = [(idx.date(), float(v)) for idx, v in sp.items() if _fnum(v)]
        except Exception:
            splits = []
    # Split adjustment boundary is the filing date, not the period
    # end: a value as reported at filing already reflects splits up
    # to that filing, so only splits after the filing still need
    # applying. (By period end, a pre-split quarter first reported
    # as a post-split comparative was adjusted twice and then
    # removed as an outlier.) EPS is adjusted the other way so the
    # EPS bars stay comparable across a split.
    if splits and series.get("shares_diluted"):
        series["shares_diluted"] = [
            (end, v * _split_factor_after(splits, f or end), f)
            for end, v, f in series["shares_diluted"]
        ]
    if splits and series.get("eps"):
        series["eps"] = [
            (end, v / _split_factor_after(splits, f or end), f) for end, v, f in series["eps"]
        ]
    shares_note = None
    if series.get("shares_diluted"):
        normalized, n_rescaled = _normalize_share_units(series["shares_diluted"])
        if n_rescaled:
            series["shares_diluted"] = normalized
            shares_note = (
                f"share-count unit normalization rescaled {n_rescaled} point(s) "
                "tagged in thousands/millions instead of units"
            )
    # Share-count cleaning: trailing median only (no future points).
    # Removals are flagged in shares_note, never silent; outliers are
    # never silently kept either.
    if series.get("shares_diluted"):
        pts = series["shares_diluted"]
        cleaned, removed = [], []
        for i, pt in enumerate(pts):
            prior = sorted(w for _e, w, _f in pts[max(0, i - 8) : i] if w > 0)
            if len(prior) >= 4:
                median = prior[len(prior) // 2]
                if median > 0 and not (0.4 <= pt[1] / median <= 2.5):
                    removed.append(pt[0])
                    continue
            cleaned.append(pt)
        note = None
        if removed and len(cleaned) >= 4:
            series["shares_diluted"] = cleaned
            note = (
                f"share-count cleaning removed {len(removed)} outlier point(s) "
                f"({', '.join(str(d) for d in removed[:4])}) vs trailing median"
            )
        elif removed:
            note = (
                f"share-count outliers at {', '.join(str(d) for d in removed[:4])} "
                "retained: too few points to clean safely"
            )
        if note:
            shares_note = f"{shares_note}; {note}" if shares_note else note
    price = _yf_history(ticker, period="max")
    info = fetch_description(ticker)
    dividends = []
    if yf is not None:
        try:
            div = yf.Ticker(ysym).dividends
            if div is not None and not div.empty:
                dividends = [
                    (idx.date(), float(v)) for idx, v in div.items() if _fnum(v) is not None
                ]
        except Exception:
            dividends = []
    return {
        "ticker": ticker,
        "series": series,
        "concepts": fundamentals.get("concepts", {}),
        "price": price,
        "price_source": price.attrs.get("source", "yfinance"),
        "info": info,
        "dividends": dividends,
        "sec_info": _sec_company_info(ticker),
        "partial": partial,
        "shares_note": shares_note,
    }


def _fc_monthly_close(price: pd.DataFrame) -> list[tuple]:
    """[(actual last trading date of month, close)], last 15 years.
    The date is a real session date, never a month-end label later
    than the last close."""
    if price is None or price.empty or "Close" not in price.columns:
        return []
    close = pd.to_numeric(price["Close"], errors="coerce").dropna()
    close = close[close > 0]
    if close.empty:
        return []
    by_month: dict = {}
    for idx, v in close.items():
        by_month[(idx.year, idx.month)] = (idx.date(), float(v))
    monthly = [by_month[k] for k in sorted(by_month)]
    cutoff = monthly[-1][0] - _dt.timedelta(days=365 * 15)
    return [(d, v) for d, v in monthly if d >= cutoff]


def _fc_valuation_series(data: dict) -> dict:
    """Monthly valuation history: trailing P/E, P/S, P/B, EV/EBITDA,
    dividend yield. Fundamentals align by filing date (no lookahead),
    inputs older than ~200 days are dropped, TTM components must
    share a period end, and balance-sheet components must be present
    (missing is omitted, never zero) and contemporaneous."""
    s = data["series"]
    monthly = _fc_monthly_close(data["price"])
    out: dict[str, list[tuple]] = {
        "pe": [],
        "ps": [],
        "pb": [],
        "ev_ebitda": [],
        "ev_ebit": [],
        "adj_fcf_yield": [],
        "div_yield": [],
    }
    if not monthly:
        return out
    ni_ttm = _fc_ttm(s.get("net_income", []))
    rev_ttm = _fc_ttm(s.get("revenue", []))
    op_ttm = _fc_ttm(s.get("operating_income", []))
    da_ttm = _fc_ttm(s.get("da", []))
    ocf_ttm = _fc_ttm(s.get("ocf", []))
    capex_ttm = _fc_ttm(s.get("capex", []))
    sbc_ttm = _fc_ttm(s.get("sbc", []))
    # UBER only: insurance reserve build, deducted in adj FCF on
    # top of SBC. Present only when the extension tag resolved;
    # when present, a TTM without a matching insurance point is
    # omitted rather than shown unadjusted.
    ins_ttm = _fc_ttm(s.get("insurance_reserve_build", []))
    require_insurance = bool(s.get("insurance_reserve_build"))
    dividends = data.get("dividends", [])
    ev_debt_names = [
        "debt_noncurrent",
        "debt_current",
        "st_borrowings",
        "lease_op_current",
        "lease_fin_current",
        "lease_op_noncurrent",
        "lease_fin_noncurrent",
        "preferred",
        "minority",
    ]

    def asof(name, when):
        return _fc_asof_pt(s.get(name, []), when, by_filed=True)

    def close_enough(a, b, days=100):
        return a is not None and b is not None and abs((a[0] - b[0]).days) <= days

    for when, px in monthly:
        sh = asof("shares_diluted", when)
        ni = _fc_asof_pt(ni_ttm, when, by_filed=True)
        if sh and ni and ni[1] > 0 and close_enough(sh, ni):
            out["pe"].append((when, px * sh[1] / ni[1]))
        rev = _fc_asof_pt(rev_ttm, when, by_filed=True)
        if sh and rev and rev[1] > 0 and close_enough(sh, rev):
            out["ps"].append((when, px * sh[1] / rev[1]))
        eq = asof("equity", when)
        if sh and eq and eq[1] > 0 and close_enough(sh, eq):
            out["pb"].append((when, px / (eq[1] / sh[1])))
        op = _fc_asof_pt(op_ttm, when, by_filed=True)
        da = _fc_asof_pt(da_ttm, when, by_filed=True)
        cash = asof("cash", when)
        debt_nc, debt_c = asof("debt_noncurrent", when), asof("debt_current", when)
        if (
            sh
            and op
            and da
            and op[0] == da[0]
            and (op[1] + da[1]) > 0
            and cash
            and debt_nc
            and debt_c
            and close_enough(sh, op)
            and close_enough(cash, op)
            and close_enough(debt_nc, op)
            and close_enough(debt_c, op)
        ):
            ev = px * sh[1] + debt_nc[1] + debt_c[1] - cash[1]
            usable = True
            for name in ev_debt_names[2:]:
                if s.get(name):  # concept exists for this issuer
                    comp = asof(name, when)
                    if comp is None or not close_enough(comp, op):
                        usable = False
                        break
                    ev += comp[1]
            if usable and s.get("st_investments"):
                comp = asof("st_investments", when)
                if comp is None or not close_enough(comp, op):
                    usable = False
                else:
                    ev -= comp[1]
            if usable:
                out["ev_ebitda"].append((when, ev / (op[1] + da[1])))
                if op[1] > 0:
                    out["ev_ebit"].append((when, ev / op[1]))
        ocf = _fc_asof_pt(ocf_ttm, when, by_filed=True)
        capex = _fc_asof_pt(capex_ttm, when, by_filed=True)
        sbc = _fc_asof_pt(sbc_ttm, when, by_filed=True)
        if sh and ocf and capex and sbc and ocf[0] == capex[0] == sbc[0] and close_enough(sh, ocf):
            adj_fcf = ocf[1] - capex[1] - sbc[1]
            if require_insurance:
                ins = _fc_asof_pt(ins_ttm, when, by_filed=True)
                if not ins or ins[0] != ocf[0]:
                    adj_fcf = None
                else:
                    adj_fcf -= ins[1]
            if adj_fcf is not None:
                out["adj_fcf_yield"].append((when, adj_fcf / (px * sh[1]) * 100))
        if dividends and px > 0:
            ttm_div = sum(v for d, v in dividends if when - _dt.timedelta(days=365) < d <= when)
            if ttm_div > 0:
                out["div_yield"].append((when, ttm_div / px * 100))
    for key, pts in out.items():
        if pts:
            cutoff = pts[-1][0] - _dt.timedelta(days=365 * 10)
            out[key] = [(d, v) for d, v in pts if d >= cutoff]
    return out


_FC_TUI = False  # set by render_fiscal_chart under the render lock


def _fc_card(ax, title: str, subtitle: str, sub_color: str = WHITE):
    """Qualterm card header: title, big latest value, clean axes."""
    ax.set_facecolor("#0A0A0A")
    if _FC_TUI:
        # No baked text at half-cell resolution; native caption
        # names the cards in order, log carries latest values.
        for spine in ("top", "right", "left"):
            ax.spines[spine].set_visible(False)
        ax.spines["bottom"].set_color(GRAY)
        ax.grid(True, axis="y", color=GRAY, alpha=0.35, linewidth=0.6)
        ax.set_axisbelow(True)
        ax.set_xticks([])
        ax.set_yticks([])
        return
    ax.set_title(
        title.replace("$", r"\$"),
        color=WHITE,
        loc="left",
        fontsize=16 if _FC_TUI else 11,
        fontweight="bold",
        pad=30 if _FC_TUI else 22,
    )
    ax.text(
        0,
        1.04,
        subtitle.replace("$", r"\$"),
        transform=ax.transAxes,
        color=sub_color,
        fontsize=15 if _FC_TUI else 10,
        va="bottom",
        ha="left",
    )
    for spine in ("top", "right", "left"):
        ax.spines[spine].set_visible(False)
    ax.spines["bottom"].set_color(GRAY)
    ax.grid(True, axis="y", color=GRAY, alpha=0.35, linewidth=0.6)
    ax.set_axisbelow(True)
    ax.tick_params(axis="both", labelsize=12 if _FC_TUI else 8, colors=MUTED, length=0)


def _fc_date_ticks(ax, dates: list):
    """Ticks on a real date axis (points plot vs actual dates)."""
    if not dates or _FC_TUI:
        return
    step = max(1, len(dates) // (4 if _FC_TUI else 5))
    idx = list(range(0, len(dates), step))
    ax.set_xticks([dates[i] for i in idx])
    ax.set_xticklabels([dates[i].strftime("%Y-%m") for i in idx], fontsize=11 if _FC_TUI else 7)


def _fc_line_card(ax, title, pts, fmt, color=BLUE, avg_line=False, fill=True):
    """Line card for a [(date, value, ...)] series, plotted against
    actual dates with breaks across large gaps. Returns subtitle."""
    dates = [p[0] for p in pts]
    vals = [p[1] for p in pts]
    plot_x, plot_y = [], []
    if len(pts) > 2:
        gaps = sorted((dates[i + 1] - dates[i]).days for i in range(len(dates) - 1))
        median_gap = gaps[len(gaps) // 2] or 30
        for i, (d, v) in enumerate(zip(dates, vals)):
            if i and (d - dates[i - 1]).days > max(2.5 * median_gap, median_gap + 120):
                plot_x.append(d - _dt.timedelta(days=1))
                plot_y.append(float("nan"))
            plot_x.append(d)
            plot_y.append(v)
    else:
        plot_x, plot_y = dates, vals
    ax.plot(plot_x, plot_y, color=color, linewidth=3.6 if _FC_TUI else 1.8)
    if fill:
        ax.fill_between(plot_x, plot_y, min(vals), color=color, alpha=0.10)
    if avg_line and len(vals) >= 12:
        avg = sum(vals) / len(vals)
        ax.axhline(avg, color=MUTED, linewidth=1, linestyle="--")
        if not _FC_TUI:
            ax.text(
                dates[-1],
                avg,
                f" avg {fmt(avg)}",
                color=MUTED,
                fontsize=12 if _FC_TUI else 8,
                va="bottom",
                ha="right",
            )
    _fc_date_ticks(ax, dates)
    return fmt(vals[-1])


def _fc_bar_card(ax, title, pts, fmt, color=BLUE, yoy_labels=False):
    """Quarterly bar card (last 12 quarters) at actual period-end
    dates. Returns subtitle with latest + YoY."""
    pts = [(p[0], p[1]) for p in pts[-12:]]
    dates = [d for d, _ in pts]
    vals = [v for _, v in pts]
    colors = [color if v >= 0 else RED for v in vals]
    ax.bar(dates, vals, color=colors, width=68 if _FC_TUI else 55)
    top = max(vals) if vals else 0
    bottom = min(vals) if vals else 0
    span = (top - bottom) or 1
    ax.set_ylim(bottom - span * 0.12, top + span * 0.22)
    for i, (d, v) in enumerate(pts if not _FC_TUI else []):
        label = fmt(v)
        if yoy_labels:
            yoy = _kpi_yoy(pts[: i + 1], "quarterly")
            if yoy is not None:
                label += f"\n{yoy:+.0f}%"
        ax.text(
            d,
            v + span * 0.03 if v >= 0 else v - span * 0.03,
            label.replace("$", r"\$"),
            color=WHITE,
            fontsize=11 if _FC_TUI else 7,
            ha="center",
            va="bottom" if v >= 0 else "top",
        )
    from matplotlib.ticker import FuncFormatter

    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: _fmt_compact(v)))
    step = max(1, len(dates) // 6)
    ax.set_xticks(dates[::step])
    ax.set_xticklabels(
        [_kpi_period_label(dates[i], "quarterly") for i in range(0, len(dates), step)],
        fontsize=10 if _FC_TUI else 6,
    )
    yoy = _kpi_yoy(pts, "quarterly")
    sub = fmt(vals[-1])
    if yoy is not None:
        sub += f"  ({yoy:+.1f}% YoY)"
    return sub


def _anomaly_lines(ticker: str, s: dict) -> list[str]:
    """Flag large one-time TTM items: impairment, restructuring,
    other nonoperating over 2% of TTM revenue; tax rate outside
    0-35% of pretax; NFLX operating cash flow spike consistent
    with a one-time termination fee inflow (included in FCF per
    Anurag rule, flagged, never silently excluded)."""
    out = []
    rev_ttm = _fc_ttm(s.get("revenue", []))
    rev = rev_ttm[-1][1] if rev_ttm else None
    labels = {
        "impairment": "Impairment",
        "restructuring": "Restructuring",
        "other_nonoperating": "Other nonoperating",
    }
    for key, label in labels.items():
        ttm = _fc_ttm(s.get(key, []))
        if ttm and rev and abs(ttm[-1][1]) > 0.02 * abs(rev):
            out.append(
                f"  Anomaly: {label} {_fmt_compact(ttm[-1][1], money=True)} TTM to {ttm[-1][0]}"
                f" ({abs(ttm[-1][1]) / abs(rev) * 100:.1f}% of revenue), one-time candidate"
            )
    tax_ttm, pre_ttm = _fc_ttm(s.get("tax", [])), _fc_ttm(s.get("pretax", []))
    if tax_ttm and pre_ttm and pre_ttm[-1][1] > 0:
        rate = tax_ttm[-1][1] / pre_ttm[-1][1] * 100
        if rate < 0 or rate > 35:
            out.append(
                f"  Anomaly: tax {_fmt_compact(tax_ttm[-1][1], money=True)} TTM to {tax_ttm[-1][0]}"
                f" is {rate:.1f}% of pretax, outside 0-35% band"
            )
    if ticker == "NFLX":
        ocf_ttm = _fc_ttm(s.get("ocf", []))
        if len(ocf_ttm) >= 5 and rev:
            prior = ocf_ttm[-5][1]
            jump = ocf_ttm[-1][1] - prior
            if jump > 0.03 * abs(rev) and jump > 1e9:
                out.append(
                    f"  Anomaly: NFLX operating cash flow TTM up {_fmt_compact(jump, money=True)} YoY"
                    " to " + str(ocf_ttm[-1][0]) + "; one-time termination fee candidate,"
                    " included in adjusted FCF per rule, not excluded"
                )
    return out


@_render_locked
def render_fiscal_chart(
    ticker: str, data: dict, out_path: Path, tui: bool = False, view: str = "fundamentals"
) -> tuple[Path, list[str]]:
    """Qualterm chart grid for one tab (fundamentals or metrics). Returns
    (png_path, table_lines) where table_lines carry each card's latest
    value, source, and the omitted list."""
    import matplotlib.pyplot as plt
    from matplotlib.ticker import FuncFormatter

    global _FC_TUI
    _FC_TUI = tui
    _mpl_style()
    # Valuation uses (end, value, filed) triples; cards use pairs.
    s = {name: [(p[0], p[1]) for p in pts] for name, pts in data["series"].items()}
    info = data.get("info", {})
    val = _fc_valuation_series(data)
    rev_latest = s["revenue"][-1][0] if s.get("revenue") else None

    def _current(name):
        pts = s.get(name, [])
        return bool(pts) and rev_latest is not None and (rev_latest - pts[-1][0]).days <= 200

    # Bank classification: SEC SIC / industry first; the old
    # no-gross-profit heuristic only as a labelled fallback, and
    # only when revenue is present (missing revenue is a data gap,
    # not a bank).
    sec_info = data.get("sec_info", {}) or {}
    sic = str(sec_info.get("sic", ""))
    industry = str(info.get("industry", "") or sec_info.get("sic_description", ""))
    if sic.isdigit() and 6000 <= int(sic) <= 6199:
        is_bank, bank_label = True, f"bank (SIC {sic})"
    elif "bank" in industry.lower():
        is_bank, bank_label = True, f"bank (industry: {industry})"
    elif sic or industry:
        is_bank, bank_label = False, ""
    elif s.get("revenue") and not _current("gross_profit") and not _current("operating_income"):
        is_bank = True
        bank_label = (
            "bank-like (heuristic: no gross profit/operating income tagged; SIC unavailable)"
        )
    else:
        is_bank, bank_label = False, ""
    cards: list[tuple[str, callable]] = []
    lines: list[str] = []
    omitted: list[str] = []

    def money(v):
        return _fmt_compact(v, money=True)

    def mult(v):
        return f"{v:.1f}x"

    def pct(v):
        return f"{v:.1f}%"

    # 1. Drawdown from all-time high (weekly closes, full history).
    price = data["price"]
    if price is not None and not price.empty:
        close = price["Close"].dropna()
        weekly = close.resample("W").last().dropna()
        ath = weekly.cummax()
        dd = (weekly / ath - 1) * 100
        pts = [(idx.date(), float(v)) for idx, v in dd.items()]
        ath_price = float(close.max())
        ath_date = close.idxmax().date()
        cur_dd = pts[-1][1]
        max_dd = min(v for _, v in pts)

        def draw_dd(ax, pts=pts, cur_dd=cur_dd, ath_price=ath_price, ath_date=ath_date):
            dates = [d for d, _ in pts]
            vals = [v for _, v in pts]
            ax.plot(dates, vals, color=RED, linewidth=3.4 if _FC_TUI else 1.4)
            ax.fill_between(dates, vals, 0, color=RED, alpha=0.22)
            ax.axhline(0, color=MUTED, linewidth=0.8)
            _fc_date_ticks(ax, dates)
            ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:.0f}%"))
            sub = f"{cur_dd:.1f}%  (ATH ${ath_price:,.2f} on {ath_date})"
            _fc_card(ax, "Drawdown from all-time high", sub, RED if cur_dd < -1 else GREEN)

        cards.append(("Drawdown from all-time high", draw_dd))
        lines.append(
            f"  {'Drawdown from ATH':<34}{cur_dd:>10.1f}%  ATH ${ath_price:,.2f} {ath_date},"
            f" worst {max_dd:.1f}%  [{data['price_source']} split-adj close]"
        )
    else:
        omitted.append("Drawdown from all-time high (no price history)")

    # 2. Historical trailing P/E + current forward P/E marker.
    fwd_pe = _fnum(info.get("forwardPE"))
    if fwd_pe is not None and fwd_pe <= 0:
        fwd_pe = None
    fwd_eps = _fnum(info.get("forwardEps"))
    if len(val["pe"]) >= 12 or fwd_pe is not None:

        def draw_pe(ax, pts=val["pe"], fwd_pe=fwd_pe):
            if len(pts) >= 2:
                sub = _fc_line_card(ax, "P/E", pts, mult, color=YELLOW, avg_line=True)
                sub += " trailing"
                marker_date = pts[-1][0]
            else:
                sub = "trailing n/a"
                marker_date = _dt.datetime.now(ZoneInfo("America/New_York")).date()
                ax.set_xlim(marker_date - _dt.timedelta(days=365), marker_date)
            if fwd_pe is not None:
                # Current-only marker at the latest date, never a
                # line spanning trailing history.
                ax.scatter([marker_date], [fwd_pe], color=GREEN, marker="D", s=45, zorder=5)
                if not _FC_TUI:
                    ax.text(
                        marker_date,
                        fwd_pe,
                        f" fwd {fwd_pe:.1f}x (current)",
                        color=GREEN,
                        fontsize=12 if _FC_TUI else 8,
                        va="bottom",
                        ha="right",
                    )
                sub += f"  |  {fwd_pe:.1f}x forward (current only)"
            _fc_card(ax, "Price / earnings (trailing)", sub)

        cards.append(("P/E (trailing)", draw_pe))
        trailing_s = f"{val['pe'][-1][1]:>10.1f}x" if val["pe"] else f"{'n/a':>10}"
        lines.append(
            f"  {'P/E trailing':<34}{trailing_s}"
            + (
                f"  forward {fwd_pe:.1f}x (fwd EPS {fwd_eps}, yfinance info, current only)"
                if fwd_pe is not None
                else "  forward n/a"
            )
            + "  [mkt cap / TTM net income by filing date, diluted shares approx, EDGAR]"
        )
    else:
        omitted.append("Historical P/E (TTM EPS history too thin or negative)")

    # 3-5. P/S, P/B, EV/EBITDA (or ROE for banks).
    for key, title, note in (
        ("ps", "Price / sales (TTM)", "mkt cap / TTM revenue, diluted shares approx"),
        ("pb", "Price / book", "price / (equity per diluted share) approx"),
    ):
        if len(val[key]) >= 12:

            def draw_mult(ax, pts=val[key], title=title):
                sub = _fc_line_card(ax, title, pts, mult, color=BLUE, avg_line=True)
                _fc_card(ax, title, sub)

            cards.append((title, draw_mult))
            lines.append(f"  {title:<34}{val[key][-1][1]:>10.1f}x  [{note}, EDGAR]")
        else:
            omitted.append(f"{title} (history too thin)")

    if is_bank:
        # ROE (TTM net income / latest equity) replaces EV/EBITDA.
        ni_ttm = _fc_ttm(s.get("net_income", []))
        roe_pts = []
        # _fc_ttm points are (end, value, filed) triples even when
        # the input series was pairs -- unpack all three (the COF
        # FC pilot crash: 'too many values to unpack (expected 2)').
        for end, ni, _filed in ni_ttm:
            eq = _fc_asof(s.get("equity", []), end)
            if eq and eq > 0:
                roe_pts.append((end, ni / eq * 100))
        roe_pts = roe_pts[-40:]
        if len(roe_pts) >= 8:

            def draw_roe(ax, pts=roe_pts):
                sub = _fc_line_card(ax, "ROE", pts, pct, color=GREEN, avg_line=True)
                _fc_card(ax, "Return on equity (TTM)", sub)

            cards.append(("ROE (TTM)", draw_roe))
            lines.append(
                f"  {'ROE (TTM)':<34}{roe_pts[-1][1]:>10.1f}%  [TTM net income / equity, EDGAR]"
            )
        else:
            omitted.append("ROE (history too thin)")
        omitted.append(f"EV/EBITDA (not meaningful for a {bank_label} balance sheet)")
    elif len(val["ev_ebitda"]) >= 12:

        def draw_ev(ax, pts=val["ev_ebitda"]):
            sub = _fc_line_card(ax, "EV/EBITDA", pts, mult, color=ORANGE, avg_line=True)
            _fc_card(ax, "EV / EBITDA (TTM)", sub)

        cards.append(("EV/EBITDA", draw_ev))
        lines.append(
            f"  {'EV/EBITDA':<34}{val['ev_ebitda'][-1][1]:>10.1f}x"
            "  [EV approx: mkt cap + debt - cash; EBITDA = op inc + D&A, EDGAR]"
        )
    else:
        omitted.append("EV/EBITDA (operating income / D&A history too thin)")

    # UBER adj FCF also deducts the insurance reserve build when
    # that series resolved; the label says so only then.
    has_insurance = bool(s.get("insurance_reserve_build"))
    adj_fcf_formula = "OCF - capex - SBC" + (" - insurance reserve build" if has_insurance else "")
    for key, title, fmt, note in (
        ("ev_ebit", "EV/EBIT", mult, "EV approx / TTM operating income, EDGAR"),
        ("adj_fcf_yield", "Adj FCF yield", pct, f"TTM ({adj_fcf_formula}) / mkt cap, EDGAR"),
    ):
        if not is_bank and len(val.get(key, [])) >= 12:

            def draw_val(ax, pts=val[key], title=title, fmt=fmt):
                sub = _fc_line_card(ax, title, pts, fmt, color=GREEN, avg_line=True)
                _fc_card(ax, title, sub)

            cards.append((title, draw_val))
            lines.append(f"  {title:<34}{fmt(val[key][-1][1]):>10}  [{note}]")
        elif not is_bank:
            omitted.append(f"{title} (history too thin)")

    # 6. Revenue quarterly bars with YoY labels.
    if len(s.get("revenue", [])) >= 8:

        def draw_rev(ax, pts=s["revenue"]):
            sub = _fc_bar_card(ax, "Revenue", pts, money, color=BLUE, yoy_labels=True)
            _fc_card(ax, "Revenue (quarterly)", sub)

        cards.append(("Revenue (quarterly)", draw_rev))
        rev = s["revenue"]
        lines.append(
            f"  {'Revenue (quarter)':<34}{money(rev[-1][1]):>10}  {rev[-1][0]}"
            f"  [EDGAR {data['concepts'].get('revenue', '')}]"
        )
    else:
        omitted.append("Revenue bars (quarterly history too thin)")

    # 7. EPS quarterly bars.
    if len(s.get("eps", [])) >= 8:

        def draw_eps(ax, pts=s["eps"]):
            sub = _fc_bar_card(ax, "EPS", pts, lambda v: f"${v:.2f}", color=GREEN)
            _fc_card(ax, "Diluted EPS (quarterly)", sub)

        cards.append(("Diluted EPS (quarterly)", draw_eps))
        eps = s["eps"]
        lines.append(f"  {'Diluted EPS (quarter)':<34}${eps[-1][1]:>9.2f}  {eps[-1][0]}  [EDGAR]")
    else:
        omitted.append("EPS bars (quarterly history too thin)")

    # 8. Margins (gross / operating / net, whichever exist).
    margin_series = []
    rev_by_end = dict(s.get("revenue", []))
    if _current("gross_profit"):
        margin_series.append(("Gross", s["gross_profit"], ORANGE))
    elif s.get("cost_of_revenue"):
        gross = [(e, rev_by_end[e] - v) for e, v in s["cost_of_revenue"] if e in rev_by_end]
        if gross:
            margin_series.append(("Gross", gross, ORANGE))
    if _current("operating_income"):
        margin_series.append(("Operating", s["operating_income"], BLUE))
    if s.get("net_income"):
        margin_series.append(("Net", s["net_income"], GREEN))
    margin_pts = []
    for label, pts, color in margin_series:
        mp = [(e, v / rev_by_end[e] * 100) for e, v in pts if e in rev_by_end and rev_by_end[e]][
            -20:
        ]
        if len(mp) >= 8:
            margin_pts.append((label, mp, color))
    if margin_pts:

        def draw_margins(ax, margin_pts=margin_pts):
            subs = []
            for label, mp, color in margin_pts:
                ax.plot(
                    [d for d, _ in mp],
                    [v for _, v in mp],
                    color=color,
                    linewidth=3.6 if _FC_TUI else 1.8,
                    label=label,
                )
                subs.append(f"{label} {mp[-1][1]:.1f}%")
            _fc_date_ticks(ax, [d for d, _ in margin_pts[-1][1]])
            ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:.0f}%"))
            if not _FC_TUI:
                ax.legend(
                    loc="best", facecolor="#0A0A0A", edgecolor=GRAY, labelcolor=WHITE, fontsize=8
                )
            _fc_card(ax, "Margins (quarterly)", "  |  ".join(subs))

        cards.append(("Margins", draw_margins))
        lines.append(
            "  "
            + f"{'Margins (quarter)':<34}"
            + "  ".join(f"{label} {mp[-1][1]:.1f}%" for label, mp, _ in margin_pts)
            + "  [EDGAR]"
        )
    else:
        omitted.append("Margins (revenue history too thin)")

    # 9. FCF quarterly bars (non-banks) / book value per share (banks).
    if not is_bank and s.get("ocf") and s.get("capex"):
        capex_by_end = dict(s["capex"])
        sbc_by_end = dict(s.get("sbc", []))
        ins_by_end = dict(s.get("insurance_reserve_build", []))
        # Adjusted FCF by default: OCF - capex - SBC, and for UBER
        # minus the insurance reserve build when that series
        # resolved. Quarters without every required tag are
        # dropped, never shown unadjusted or partly adjusted.
        fcf = [
            (e, v - capex_by_end[e] - sbc_by_end[e] - ins_by_end.get(e, 0.0))
            for e, v in s["ocf"]
            if e in capex_by_end and e in sbc_by_end and (not has_insurance or e in ins_by_end)
        ]
        if len(fcf) >= 8:

            def draw_fcf(ax, pts=fcf):
                sub = _fc_bar_card(ax, "Adj FCF", pts, money, color=GREEN, yoy_labels=True)
                _fc_card(ax, "Adj FCF (quarterly)", sub)

            cards.append(("Adj FCF (quarterly)", draw_fcf))
            lines.append(
                f"  {'Adj FCF (quarter)':<34}{money(fcf[-1][1]):>10}  {fcf[-1][0]}"
                f"  [{adj_fcf_formula}, EDGAR]"
            )
        else:
            omitted.append("Adj FCF bars (cash-flow/SBC quarters too thin)")
    elif is_bank:
        omitted.append(f"FCF (not meaningful for a {bank_label} balance sheet)")
    else:
        omitted.append("Adj FCF bars (operating cash flow / capex / SBC not tagged)")

    # 10. Shares outstanding (diluted weighted average, quarterly).
    if len(s.get("shares_diluted", [])) >= 8:
        sh_pts = s["shares_diluted"][-40:]

        def draw_shares(ax, pts=sh_pts):
            sub = _fc_line_card(
                ax, "Shares", pts, lambda v: _fmt_compact(v), color=MUTED, fill=False
            )
            ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: _fmt_compact(v)))
            _fc_card(ax, "Diluted shares outstanding", sub)

        cards.append(("Diluted shares outstanding", draw_shares))
        last = sh_pts[-1][1]
        lines.append(
            f"  {'Diluted shares':<34}{_fmt_compact(last):>10}"
            f"{_shares_change_note(s['shares_diluted'])}  [EDGAR]"
        )
    else:
        omitted.append("Shares outstanding (history too thin)")

    # 11. Dividend yield history.
    if len(val["div_yield"]) >= 12:

        def draw_yield(ax, pts=val["div_yield"]):
            sub = _fc_line_card(ax, "Yield", pts, pct, color=GREEN)
            ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:.2f}%"))
            _fc_card(ax, "Dividend yield (TTM dividends / price)", sub)

        cards.append(("Dividend yield", draw_yield))
        lines.append(
            f"  {'Dividend yield':<34}{val['div_yield'][-1][1]:>10.2f}%"
            "  [TTM dividends per share / price, yfinance]"
        )
    else:
        omitted.append("Dividend yield (no dividend history)")

    # 12. Book value + tangible book value per share.
    bvps, tbvps = [], []
    for end, eq in s.get("equity", []):
        sh = _fc_asof(s.get("shares_diluted", []), end)
        if not sh:
            continue
        bvps.append((end, eq / sh))
        gw = _fc_asof(s.get("goodwill", []), end)
        intang = _fc_asof(s.get("intangibles", []), end)
        if gw is not None and intang is not None:
            tbvps.append((end, (eq - gw - intang) / sh))
    bvps, tbvps = bvps[-40:], tbvps[-40:]
    if len(bvps) >= 8:

        def draw_bv(ax, bvps=bvps, tbvps=tbvps):
            ax.plot(
                [d for d, _ in bvps],
                [v for _, v in bvps],
                color=BLUE,
                linewidth=3.6 if _FC_TUI else 1.8,
                label="Book",
            )
            sub = f"Book ${bvps[-1][1]:,.2f}"
            if len(tbvps) >= 8:
                ax.plot(
                    [d for d, _ in tbvps],
                    [v for _, v in tbvps],
                    color=ORANGE,
                    linewidth=3.6 if _FC_TUI else 1.8,
                    label="Tangible",
                )
                sub += f"  |  Tangible ${tbvps[-1][1]:,.2f}"
                if not _FC_TUI:
                    ax.legend(
                        loc="best",
                        facecolor="#0A0A0A",
                        edgecolor=GRAY,
                        labelcolor=WHITE,
                        fontsize=8,
                    )
            _fc_date_ticks(ax, [d for d, _ in bvps])
            _fc_card(ax, "Book value per share", sub)

        cards.append(("Book value per share", draw_bv))
        lines.append(
            f"  {'Book value / share':<34}${bvps[-1][1]:>9,.2f}"
            + (f"  tangible ${tbvps[-1][1]:,.2f}" if tbvps else "")
            + "  [equity / diluted shares approx, EDGAR]"
        )
    else:
        omitted.append("Book value per share (equity history too thin)")

    lines.extend(_anomaly_lines(data.get("ticker", ""), s))
    if data.get("ticker") == "UBER" and has_insurance:
        ins_ttm = _fc_ttm(s.get("insurance_reserve_build", []))
        ttm_note = f"; TTM build {money(ins_ttm[-1][1])} to {ins_ttm[-1][0]}" if ins_ttm else ""
        lines.append(
            "  Note: UBER adj FCF deducts insurance reserve build"
            f" ({_UBER_INSURANCE_BUILD_CONCEPT}) in addition to SBC{ttm_note}"
        )
    elif data.get("ticker") == "UBER":
        lines.append(
            "  Note: UBER adj FCF does not yet deduct insurance reserve build"
            " (custom XBRL tag, see Insurance reserves KPI); treat yield as overstated"
        )
    metric_titles = {
        "Drawdown from all-time high",
        "P/E (trailing)",
        "Price / sales (TTM)",
        "Price / book",
        "ROE (TTM)",
        "EV/EBITDA",
        "EV/EBIT",
        "Adj FCF yield",
    }
    if view == "metrics":
        cards = [c for c in cards if c[0] in metric_titles]
    elif view == "fundamentals":
        cards = [c for c in cards if c[0] not in metric_titles]
    cards = cards[:12]
    if not cards:
        raise ValueError(f"no Qualterm {view} charts could be built from available data")
    # Half-cell TUI: 2 columns, not 3. Three columns squeezed into
    # terminal width turned every card into pixel blocks (NFLX KPI
    # screenshot, Dec 18, 2026).
    cols = 2 if tui else 3
    rows = (len(cards) + cols - 1) // cols
    fig, axes = plt.subplots(
        rows, cols, figsize=(13, 3.4 * rows + 0.4) if tui else (16, 3.1 * rows + 0.9), dpi=110
    )
    axes = list(axes.flat) if hasattr(axes, "flat") else [axes]
    for ax, (_title, draw) in zip(axes, cards):
        draw(ax)
    for ax in axes[len(cards) :]:
        ax.axis("off")
    if not tui:
        fig.suptitle(
            f"{ticker} {view.title()}  --  Qualterm"
            "  (price: yfinance split-adj close; fundamentals: SEC EDGAR XBRL)",
            color=YELLOW,
            fontsize=13,
            x=0.01,
            ha="left",
        )
    fig.tight_layout(rect=[0, 0, 1, 0.97] if not tui else [0, 0, 1, 1])
    fig.savefig(out_path, facecolor="black")
    plt.close(fig)
    if data.get("shares_note"):
        lines.append(f"  Note: {data['shares_note']}")
    if data.get("partial"):
        lines.append("  Note: fundamentals fetch was partial; result cached only briefly.")
    if omitted:
        lines.append("  Omitted (no reliable data, not invented):")
        lines.extend(f"  - {o}" for o in omitted)
    return out_path, lines


def render_kpi_screen(ticker, kpi_series, fc_data, out_path, tab="fundamentals", tui=False):
    """KPI screen: Fundamentals / Metrics tabs. Each tab stacks the
    former FC chart cards for that tab above the KPI cards split by
    format (money KPIs under Fundamentals, count/pct KPIs under
    Metrics), with a tab bar drawn on top, active tab orange."""
    from PIL import Image, ImageDraw, ImageFont

    tmp_fc = out_path.with_suffix(".fc.png")
    tmp_kpi = out_path.with_suffix(".kpi.png")
    parts = []
    lines = []
    if fc_data:
        try:
            _, lines = render_fiscal_chart(ticker, fc_data, tmp_fc, tui=tui, view=tab)
            parts.append(tmp_fc)
        except Exception as e:
            lines.append(f"  Note: fiscal chart failed ({type(e).__name__}: {e})")
    want_money = tab == "fundamentals"
    sel = [x for x in kpi_series if (x["fmt"] == "money") == want_money] or list(kpi_series)
    if sel:
        try:
            render_kpi_chart(ticker, sel, tmp_kpi, tui=tui)
            parts.append(tmp_kpi)
        except Exception as e:
            lines.append(f"  Note: KPI chart failed ({type(e).__name__}: {e})")
    if not parts:
        raise ValueError(f"no KPI {tab} charts could be built from available data")
    imgs = [Image.open(p).convert("RGB") for p in parts]
    bar_h = 64
    if tui and len(imgs) == 2:
        # Half-cell display preserves aspect ratio inside a wide,
        # short widget: a tall stacked image shrinks to a narrow
        # column of pixel blocks (NFLX KPI screenshot, Dec 18,
        # 2026). Side by side keeps the combined image wide.
        height = max(i.height for i in imgs)
        imgs = [
            i.resize((int(i.width * height / i.height), height)) if i.height != height else i
            for i in imgs
        ]
        width = sum(i.width for i in imgs)
        out = Image.new("RGB", (width, bar_h + height), (0, 0, 0))
    else:
        width = max(i.width for i in imgs)
        imgs = [
            i.resize((width, int(i.height * width / i.width))) if i.width != width else i
            for i in imgs
        ]
        out = Image.new("RGB", (width, bar_h + sum(i.height for i in imgs)), (0, 0, 0))
    draw = ImageDraw.Draw(out)
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 30)
        small = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 24)
    except Exception:
        font = small = ImageFont.load_default()
    draw.text((16, 14), f"{ticker} KPI", fill=(255, 165, 0), font=font)
    x = 16 + draw.textlength(f"{ticker} KPI", font=font) + 40
    for name in ("Fundamentals", "Metrics"):
        active = name.lower() == tab
        w = draw.textlength(name, font=font) + 32
        if active:
            draw.rounded_rectangle([x, 8, x + w, bar_h - 8], radius=10, fill=(255, 165, 0))
            draw.text((x + 16, 14), name, fill=(0, 0, 0), font=font)
        else:
            draw.rounded_rectangle(
                [x, 8, x + w, bar_h - 8], radius=10, outline=(120, 120, 120), width=2
            )
            draw.text((x + 16, 14), name, fill=(200, 200, 200), font=font)
        x += w + 16
    draw.text((x + 8, 20), "switch: KPI FUND | KPI METRICS", fill=(150, 150, 150), font=small)
    if tui and len(imgs) == 2:
        x = 0
        for i in imgs:
            out.paste(i, (x, bar_h))
            x += i.width
    else:
        y = bar_h
        for i in imgs:
            out.paste(i, (0, y))
            y += i.height
    out.save(out_path)
    for p in parts:
        p.unlink(missing_ok=True)
    return out_path, lines


# ---------------------------------------------------------------- backtest
# 0.1% fee + 0.1% slippage per side, signal on close t, fill at open
# t+1, last 30% of the evaluated sample out-of-sample. See
# backtest_sma() docstring.


def _metrics(equity: pd.Series) -> dict:
    """CAGR, max drawdown, Sharpe (annualised, rf=0), total return.
    Non-positive equity ratios and zero-variance returns yield NaN
    (rendered n/a), never complex/negative-power artefacts."""
    nan = float("nan")
    eq = equity.dropna()
    eq = eq[eq.apply(lambda v: math.isfinite(float(v)))]
    if len(eq) < 2 or float(eq.iloc[0]) <= 0:
        return {"cagr": nan, "mdd": nan, "sharpe": nan, "total_return": nan}
    rets = eq.pct_change().dropna()
    years = max((eq.index[-1] - eq.index[0]).days / 365.25, 1e-9)
    ratio = float(eq.iloc[-1] / eq.iloc[0])
    cagr = ratio ** (1.0 / years) - 1.0 if ratio > 0 else nan
    dd = float((eq / eq.cummax() - 1.0).min())
    std = float(rets.std()) if len(rets) > 1 else nan
    sharpe = float(rets.mean() / std * math.sqrt(252)) if std and math.isfinite(std) else nan
    return {"cagr": cagr, "mdd": dd, "sharpe": sharpe, "total_return": ratio - 1.0}


def backtest_sma(
    ticker: str, fast: int = 50, slow: int = 200, fee: float = 0.001, slippage: float = 0.001
) -> dict:
    """SMA crossover backtest, requested 10y daily data (actual span
    reported, never labelled 10y when shorter).

    Fill economics (true next-bar): signal from close t, fill at
    open t+1, earn open t+1 -> open t+2 while held. The overnight
    gap from signal close to fill open is never earned, on entries
    or exits. When OHLC opens are unavailable, fills fall back to
    the next close (signal t earns close t+1 -> close t+2), which
    also excludes the gap. Returns use Adj Close when available
    (dividends credited; opens scaled by the Adj/Close factor),
    else Close with dividends excluded; the series used is reported
    in 'price_series' and the fill model in 'fill'.

    Costs: fee+slippage per side on every position change, charged
    to both the rule and buy & hold (entry + forced final exit).
    Warmup (first `slow` bars) is excluded from both curves and the
    CAGR clock. Last 30% of the evaluated period is out-of-sample,
    rebased on the bar before the split so the boundary return and
    any boundary trade cost are counted. 'n_trades' counts position
    changes (entries + exits, excluding the forced final close);
    see 'trades_definition'. Plain pandas engine; no vectorbt.
    """
    if (
        not isinstance(fast, int)
        or isinstance(fast, bool)
        or not isinstance(slow, int)
        or isinstance(slow, bool)
        or not (1 <= fast < slow)
    ):
        return {
            "error": f"invalid SMA periods fast={fast!r} slow={slow!r} (need 1 <= fast < slow)",
            "ticker": ticker,
            "fast": fast,
            "slow": slow,
        }
    if (
        _fnum(fee) is None
        or _fnum(slippage) is None
        or fee < 0
        or slippage < 0
        or fee + slippage >= 0.1
    ):
        return {"error": "invalid fee/slippage", "ticker": ticker, "fast": fast, "slow": slow}
    if not _valid_ticker(ticker):
        return {"error": f"invalid ticker {ticker!r}", "ticker": ticker, "fast": fast, "slow": slow}
    df = _yf_history(ticker, period="10y")
    if df.empty or "Close" not in df.columns or len(df) < slow + 30:
        return {
            "error": f"Not enough history for {ticker} "
            f"(got {len(df)} bars, need at least {slow + 30}). "
            f"Source: {df.attrs.get('source', 'unknown')}",
            "ticker": ticker,
            "fast": fast,
            "slow": slow,
        }
    d = df.copy()
    for col in ("Open", "Close", "Adj Close"):
        if col in d.columns:
            d[col] = pd.to_numeric(d[col], errors="coerce")
    d = d.dropna(subset=["Close"])
    d = d[(d["Close"] > 0) & d["Close"].apply(lambda v: math.isfinite(float(v)))]
    close = d["Close"]
    if len(close) < slow + 30:
        return {
            "error": f"Not enough valid bars for {ticker} (got {len(close)})",
            "ticker": ticker,
            "fast": fast,
            "slow": slow,
        }
    adj = d["Adj Close"] if "Adj Close" in d.columns else None
    use_adj = (
        adj is not None and adj.notna().sum() >= len(close) * 0.95 and (adj.dropna() > 0).all()
    )
    ret_close = adj.reindex(close.index).ffill() if use_adj else close
    price_series = (
        "Adj Close (total return, dividends credited)"
        if use_adj
        else "Close (price only, dividends excluded)"
    )
    sma_f = close.rolling(fast).mean()
    sma_s = close.rolling(slow).mean()
    signal = (sma_f > sma_s).astype(float)
    signal[sma_s.isna()] = float("nan")

    opens = d["Open"] if "Open" in d.columns else None
    use_open = (
        opens is not None
        and opens.reindex(close.index).notna().sum() >= len(close) * 0.95
        and (opens.dropna() > 0).all()
    )
    cost = fee + slippage
    if use_open:
        factor = (ret_close / close).replace([float("inf"), float("-inf")], float("nan")).ffill()
        open_adj = (opens.reindex(close.index) * factor).ffill()
        # Return indexed at bar t is open[t-1] -> open[t], held per
        # signal at close t-2 (fill open t-1). Gap close t-2 ->
        # open t-1 is excluded.
        bar_rets = open_adj.pct_change()
        pos = signal.shift(2)
        fill = "next open (signal close t, fill open t+1)"
    else:
        bar_rets = ret_close.pct_change()
        pos = signal.shift(2)  # fill at next close t+1, earn t+1 -> t+2
        fill = "next close (opens unavailable; signal close t, fill close t+1)"
    # Evaluated period starts at the first bar a position can be
    # held; equity is 1.0 on the entry bar before it.
    first_ret = slow + 1  # signal at slow-1, first earned return here
    idx = close.index
    pos_eval = pos.iloc[first_ret:].fillna(0.0)
    rets_eval = bar_rets.iloc[first_ret:].fillna(0.0)
    changes = pos_eval.diff()
    changes.iloc[0] = pos_eval.iloc[0]  # entry from flat at evaluation start
    strat_rets = (1.0 + pos_eval * rets_eval) * (1.0 - changes.abs() * cost) - 1.0
    bh_rets = rets_eval.copy()
    bh_rets.iloc[0] = (1.0 + rets_eval.iloc[0]) * (1.0 - cost) - 1.0  # entry cost
    # Forced final liquidation for both, cost on the final bar.
    if pos_eval.iloc[-1] > 0:
        strat_rets.iloc[-1] = (1.0 + strat_rets.iloc[-1]) * (1.0 - cost) - 1.0
    bh_rets.iloc[-1] = (1.0 + bh_rets.iloc[-1]) * (1.0 - cost) - 1.0
    base_date = idx[first_ret - 1]
    strat_eq = pd.concat([pd.Series([1.0], index=[base_date]), (1.0 + strat_rets).cumprod()])
    bh_eq = pd.concat([pd.Series([1.0], index=[base_date]), (1.0 + bh_rets).cumprod()])
    n_eval = len(strat_eq)
    split = int(n_eval * 0.7)
    split = min(max(split, 2), n_eval - 1)
    n_trades = int((changes.abs() > 0).sum())
    n_entries = int((changes > 0).sum())
    actual_years = (idx[-1] - base_date).days / 365.25
    return {
        "ticker": ticker,
        "fast": fast,
        "slow": slow,
        "bars": n_eval - 1,
        "total_bars": len(close),
        "warmup_bars": slow,
        "actual_years": actual_years,
        "start": str(base_date.date()),
        "end": str(idx[-1].date()),
        "split_date": str(strat_eq.index[split].date()),
        "oos_base_date": str(strat_eq.index[split - 1].date()),
        "n_trades": n_trades,
        "n_entries": n_entries,
        "trades_definition": (
            "position changes (entries + exits) in the evaluated period, "
            "excluding the forced final liquidation"
        ),
        "fill": fill,
        "price_series": price_series,
        "cost_per_side": cost,
        "source": df.attrs.get("source", "yfinance"),
        "in_sample": {
            "rule": _metrics(strat_eq.iloc[:split]),
            "buy_hold": _metrics(bh_eq.iloc[:split]),
        },
        "out_of_sample": {
            "rule": _metrics(strat_eq.iloc[split - 1 :] / strat_eq.iloc[split - 1]),
            "buy_hold": _metrics(bh_eq.iloc[split - 1 :] / bh_eq.iloc[split - 1]),
        },
        "equity_rule": strat_eq,
        "equity_bh": bh_eq,
    }


# ---------------------------------------------------------------- Textual UI

CSS = """
Screen { background: black; color: #FFFFFF; }
* { color: #FFFFFF; }
#cmd { dock: top; height: 3; border: solid #333333; background: black; }
#cmd Input { background: black; color: #FFFFFF; border: none; }
#ticker_header { dock: top; height: 1; background: black; display: none; }
#world_panel { display: none; height: 16; border: solid #333333; background: black; padding: 0 1; }
#chart_wrap { display: none; height: 32; border: solid #333333; background: black; align-horizontal: center; }
#chart_caption { height: auto; padding: 0 1; background: black; }
/* auto/auto is load-bearing: textual-image only preserves aspect
   ratio when a dimension is auto. Explicit width+height (1fr/1fr)
   stretches the PNG to fill the box, which blew KPI panels into
   huge wide bars on a ~200x55 terminal (Dec 18, 2026). */
#chart_img { height: auto; width: auto; max-height: 100%; max-width: 100%; }
#body { height: 1fr; border: solid #333333; background: black; padding: 0 1; }
#status { dock: bottom; height: 1; background: black; color: #FFFFFF; }
Static { background: black; color: #FFFFFF; }
"""

HELP_TEXT = """COMMANDS  (case-insensitive, type in the top command line, Enter to run)
  <TICKER> GP              price chart: real candles + volume + SMA20/50/200
                           + technicals strip (SMA, RSI-14, MACD, Bollinger,
                           52w high, 1M/3M, rel volume, ATR)
  <TICKER> GF              fundamentals graph: revenue / net income / EPS /
                           margins (quarterly, annual if unavailable)
  <TICKER> KPI [FUND|METRICS]
                           KPI screen with Fundamentals and Metrics
                           tabs (default Fundamentals). Fundamentals:
                           revenue/EPS/FCF bars, margins, share count,
                           dividend yield, book value, plus money KPIs.
                           Metrics: drawdown, P/E, P/S, P/B, EV/EBITDA
                           (ROE for banks), plus count/pct KPIs such as
                           trips, MAPC, take rate. Company KPIs: UBER
                           insurance reserves, gross bookings; AMZN
                           AWS/ads; META Reality Labs; NVDA Data
                           Center/Gaming; GOOG YouTube/Cloud; AVGO
                           segments; ADBE RPO. SEC EDGAR XBRL + MD&A.
                           VAL opens the Metrics tab.
  <TICKER> DES             company description, market data, short interest
                           (Nasdaq) + daily short volume (FINRA)
  <TICKER> FA              financials (annual income / balance / cash flow)
  <TICKER> CN              company news, Bloomberg CN layout
  <TICKER> ANR             analyst recommendations & ratings
  <TICKER> HCP             daily price changes (last 10 sessions)
  WEI                      world equity indices
  ECO                      economic calendar (FRED key required)
  BT <TICKER> SMA <F> <S>  backtest SMA crossover (requested 10y,
                           actual span reported) 0.1% fee + 0.1%
                           slippage per side, signal close t filled
                           at open t+1, last 30% out-of-sample only
  WORLD / WEI              world panel (indices, futures, FX, 10y,
                           BTC, ETH), refreshed in place every 60s
  HELP                     this list
  Q / QUIT                 exit
Default ticker: NVDA.  Examples: NVDA GP, NVDA GF, AAPL DES, BT NVDA SMA 50 200
"""


def _pct(x):
    v = _fnum(x)
    return "n/a" if v is None else f"{v:+.2f}%"


def _money(x):
    v = _fnum(x)
    return "n/a" if v is None else f"{v:,.2f}"


def _chg_style(x) -> str:
    v = _fnum(x)
    return GREEN if v is not None and v > 0 else RED if v is not None and v < 0 else WHITE


def _provider_code(publisher: str) -> str:
    """Short Bloomberg-style source code derived from the provider name.
    Matched on prefix so variants (e.g. 'Yahoo Finance Video') map to
    the same code as the base provider."""
    known = [
        ("Bloomberg", "BN"),
        ("Reuters", "RNS"),
        ("Yahoo", "YF"),
        ("Motley Fool", "MF"),
        ("Investor's Business Daily", "IBD"),
        ("Barron's", "BARRON"),
        ("MarketWatch", "MW"),
        ("CNBC", "CNBC"),
        ("Benzinga", "BZ"),
        ("Zacks", "ZACKS"),
        ("Associated Press", "AP"),
        ("SEC EDGAR", "SEC"),
    ]
    pub = publisher or ""
    for name, code in known:
        if pub.startswith(name):
            return code
    import re

    letters = re.sub(r"[^A-Za-z]", "", pub)
    return letters[:4].upper() or "??"


def _fmt_num(x, digits: int = 0) -> str:
    v = _fnum(x)
    if v is None:
        return "n/a"
    if abs(v) >= 1e9:
        return f"{v / 1e9:,.{digits}f}B"
    if abs(v) >= 1e6:
        return f"{v / 1e6:,.{digits}f}M"
    return f"{v:,.{digits}f}"


_CMD_GEN: contextvars.ContextVar = contextvars.ContextVar("cmd_gen", default=None)


class TerminalApp(App):
    CSS = CSS
    BINDINGS = [("q", "quit", "Quit"), ("ctrl+c", "quit", "Quit")]

    def __init__(self):
        super().__init__()
        self.ticker = DEFAULT_TICKER
        self.world_rows: list[dict] = []
        self.world_source = ""
        # Pinned active-ticker header: set on the first ticker command,
        # refreshed every 5s, never scrolled away by later commands.
        self.header_ticker: str | None = None
        self.header_quote: tuple | None = None  # (price, prev_close, chg_pct)
        self.header_stale = False
        self.header_last_ok: float | None = None
        self.header_attempted = False
        self._header_timer = None
        self._header_inflight = False
        self._world_inflight = False
        self._cmd_gen = 0

    def compose(self):
        from textual.containers import Vertical
        from textual.widgets import Input, RichLog, Static

        yield Input(
            placeholder="  command:  NVDA GP  |  NVDA GF  |  NVDA KPI  |  NVDA VAL  |  NVDA CN  |  WEI  |  BT NVDA SMA 50 200  |  HELP",
            id="cmd",
        )
        yield Static("", id="ticker_header")
        yield Static("", id="world_panel")
        # One persistent image widget: reusing it (setting .image) instead
        # of remove+remount keeps the message pump idle-able. Removing and
        # remounting a HalfcellImage left the pilot's idle-wait timing out.
        # The caption is native Textual text (always sharp): chart title,
        # legend and key values live there, not only baked into the PNG.
        if ChartImage is not None:
            yield Vertical(
                Static("", id="chart_caption"), ChartImage(id="chart_img"), id="chart_wrap"
            )
        else:
            yield Vertical(Static("", id="chart_caption"), id="chart_wrap")
        yield RichLog(id="body", highlight=False, markup=False, wrap=True)
        yield Static("", id="status")

    async def on_mount(self):
        self.query_one("#cmd").focus()
        self.set_interval(1, self._tick_clock)
        self.set_interval(60, self._refresh_world)
        self._header_timer = self.set_interval(5, self._tick_header)
        self._log(HELP_TEXT)
        self._refresh_world()

    # -- pinned active-ticker header ----------------------------------
    # One Static widget, docked at the top under the command line. It
    # appears on the first ticker command, persists across every later
    # command (only the panel below it changes), and switches ticker
    # when a command for a different ticker runs. Non-ticker commands
    # (WEI, ECO, HELP, BT) leave it as-is. The 5s refresh updates only
    # this widget; it never re-renders the screen or touches scroll.
    def _set_header_ticker(self, ticker: str):
        if self.header_ticker == ticker:
            return
        self.header_ticker = ticker
        self.header_quote = None
        self.header_stale = False
        self.header_last_ok = None
        self.header_attempted = False
        self.query_one("#ticker_header").styles.display = "block"
        self._render_header()
        if not self._header_inflight:
            self.run_worker(self._load_header_quote, exclusive=False)

    def _tick_header(self):
        if self.header_ticker is None or self._header_inflight:
            return
        self.run_worker(self._load_header_quote, exclusive=False)

    async def _load_header_quote(self):
        if self._header_inflight:
            return
        ticker = self.header_ticker
        if not ticker:
            return
        self._header_inflight = True
        try:
            try:
                price, prev, chg, _src = await asyncio.to_thread(_quote, ticker)
            except Exception:
                price, prev, chg = None, None, None
            if ticker != self.header_ticker:
                return  # switched mid-fetch; never show A's price under B
            self.header_attempted = True
            if price is not None:
                # Single-bar tickers show price with chg n/a.
                self.header_quote = (price, prev, chg)
                self.header_stale = False
                self.header_last_ok = time.monotonic()
            else:
                self.header_stale = True
            self._render_header()
        finally:
            self._header_inflight = False

    def _render_header(self):
        if self.header_ticker is None:
            return
        t = Text()
        t.append(f" {self.header_ticker} ", style=f"bold {YELLOW}")
        if self.header_quote is not None:
            price, prev, chg = self.header_quote
            t.append(f"{price:,.2f}", style=YELLOW)
            if prev is not None and chg is not None:
                t.append(f"  {price - prev:+,.2f} ({chg:+.2f}%)", style=_chg_style(chg))
            else:
                t.append("  chg n/a", style=MUTED)
            if self.header_stale:
                age = (
                    f" {int(time.monotonic() - self.header_last_ok)}s"
                    if self.header_last_ok
                    else ""
                )
                t.append(f"  [stale{age}]", style=MUTED)
        elif self.header_attempted:
            t.append("unavailable (retrying every 5s)", style=MUTED)
        else:
            t.append("loading...", style=MUTED)
        self.query_one("#ticker_header").update(t)

    # -- helpers ------------------------------------------------------
    def _log(self, text):
        """Write a line to the log. Output from a superseded command
        (generation token) is dropped, so a slow earlier command can
        never overwrite a newer command's screen."""
        gen = _CMD_GEN.get()
        if gen is not None and gen != self._cmd_gen:
            return
        body = self.query_one("#body")
        if isinstance(text, Text):
            body.write(text)
        else:
            body.write(Text(str(text), style=WHITE))

    def _log_lines(self, lines):
        for ln in lines:
            self._log(ln)

    def _tick_clock(self):
        now = _dt.datetime.now(ZoneInfo("America/New_York"))
        status = market_status(now)
        st = Text()
        st.append(f" {now:%Y-%m-%d %H:%M:%S} ET  |  ", style=WHITE)
        st.append(status, style=GREEN if status == "US MARKET OPEN" else RED)
        st.append(f"  |  charts: {CHART_RENDER_MODE}", style=WHITE)
        if CHART_PROBE_ERROR:
            st.append(f" (probe: {CHART_PROBE_ERROR})", style=RED)
        st.append("  |  holiday-agnostic check  |  q to quit", style=WHITE)
        self.query_one("#status").update(st)

    def _refresh_world(self):
        if self._world_inflight:
            return
        self.run_worker(self._load_world, exclusive=False)

    async def _load_world(self):
        if self._world_inflight:
            return
        self._world_inflight = True
        try:
            rows = await asyncio.to_thread(fetch_world)
            self.world_rows = rows
            # Interval refresh updates the dedicated panel in place;
            # it never appends to the log.
            if self.query_one("#world_panel").styles.display == "block":
                self._render_world()
        except Exception as e:
            self.query_one("#world_panel").update(
                Text(f"WORLD unavailable ({type(e).__name__})", style=RED)
            )
        finally:
            self._world_inflight = False

    def _render_world(self):
        t = Text()
        t.append("WORLD", style=f"bold {YELLOW}")
        t.append("  --  indices / futures / FX / 10y / crypto  (60s refresh)\n", style=WHITE)
        t.append(f"{'Name':<16}{'Price':>14}{'Chg %':>9}  Source\n", style=WHITE)
        for r in self.world_rows:
            t.append(f"{r['name']:<16}", style=WHITE)
            t.append(f"{_money(r['price']):>14}", style=WHITE)
            t.append(f"{_pct(r['chg_pct']):>9}", style=_chg_style(r["chg_pct"]))
            t.append(f"  {r['source']}\n", style=MUTED)
        self.query_one("#world_panel").update(t)

    def _show_chart(self, png_path: Path, caption=None, rows: int = 32):
        """Display a rendered chart PNG in the TUI. Superseded
        commands never show their chart. `caption` is native text
        (title/legend/key values) shown above the image; `rows` is
        the desired panel height, capped so the log stays visible."""
        gen = _CMD_GEN.get()
        if gen is not None and gen != self._cmd_gen:
            return False
        wrap = self.query_one("#chart_wrap")
        if ChartImage is not None:
            try:
                self.query_one("#chart_img").image = str(png_path)
                self.query_one("#chart_caption").update(caption or "")
                # Size the wrap to the image at preserved aspect:
                # auto/auto image height follows width, so a fixed
                # wrap height either stretched (old 1fr CSS) or
                # overflowed. Caption lines plus border included.
                cap_text = caption.plain if hasattr(caption, "plain") else str(caption or "")
                cap_lines = (
                    sum(
                        max(1, math.ceil(len(ln) / max(40, self.size.width - 4)))
                        for ln in cap_text.split("\n")
                    )
                    if cap_text
                    else 0
                )
                img_rows = rows
                try:
                    from PIL import Image as _PILImage

                    with _PILImage.open(png_path) as _im:
                        aspect = _im.width / max(1, _im.height)
                    # Half-cell: one cell is about twice as tall as
                    # wide, so pixel aspect = cols / (2 * rows).
                    img_rows = math.ceil((self.size.width - 2) / (2 * aspect))
                except Exception:
                    pass
                max_img = max(10, self.size.height - 8 - cap_lines - 2)
                img_rows = max(10, min(img_rows, rows, max_img))
                if CHART_RENDER_MODE.startswith("halfcell"):
                    try:
                        from PIL import Image as _PILImage

                        with _PILImage.open(png_path) as _im:
                            small = grid_downscale(_im, self.size.width - 2, img_rows)
                        small_path = png_path.with_name(png_path.stem + "-grid.png")
                        small.save(small_path)
                        self.query_one("#chart_img").image = str(small_path)
                    except Exception as e:
                        self._log(f"grid downscale failed ({e}); showing original")
                wrap.styles.height = img_rows + cap_lines + 2
                wrap.styles.display = "block"
                return True
            except Exception as e:
                self._log(f"Chart image widget failed ({e}); full-res PNG: {png_path}")
        else:
            self._log("textual-image not installed; chart saved as PNG (open it to view):")
        wrap.styles.display = "none"
        return False

    async def _show_rendered(self, png: Path, caption, rows: int, tui_render):
        """Show the full-res PNG on graphics terminals; on half-cells
        render and show the large-font TUI variant instead (the
        printed Chart PNG path stays the full-res file)."""
        display = png
        if CHART_RENDER_MODE.startswith("halfcell"):
            tui_png = png.with_name(png.stem + "-tui.png")
            try:
                await asyncio.to_thread(tui_render, tui_png)
                display = tui_png
            except Exception as e:
                self._log(f"TUI chart variant failed ({e}); showing full-res PNG in panel.")
        return self._show_chart(display, caption=caption, rows=rows)

    def _hide_chart(self):
        self.query_one("#chart_wrap").styles.display = "none"
        try:
            self.query_one("#chart_caption").update("")
        except Exception:
            pass
        if ChartImage is not None:
            try:
                self.query_one("#chart_img").image = None
            except Exception:
                pass

    def _hide_world(self):
        self.query_one("#world_panel").styles.display = "none"

    # -- commands -----------------------------------------------------
    async def on_input_submitted(self, event):
        cmd = event.value.strip()
        self.query_one("#cmd").value = ""
        if not cmd:
            return
        self._log(f"\n> {cmd}")
        await self.run_command(cmd)

    async def run_command(self, cmd: str):
        parts = cmd.upper().split()
        if not parts:
            return
        self._cmd_gen += 1
        gen = self._cmd_gen
        token = _CMD_GEN.set(gen)
        try:
            if parts[0] in ("Q", "QUIT", "EXIT"):
                self.exit()
                return
            if parts[0] == "HELP":
                self._hide_chart()
                self._hide_world()
                self._log(HELP_TEXT)
                return
            if parts[0] in ("WEI", "WORLD"):
                self._hide_chart()
                self.query_one("#world_panel").styles.display = "block"
                if self.world_rows:
                    self._render_world()
                else:
                    self.query_one("#world_panel").update(Text("WORLD loading...", style=MUTED))
                self._refresh_world()
                return
            if parts[0] == "ECO":
                self._hide_chart()
                self._hide_world()
                src, lines = await asyncio.to_thread(fetch_eco)
                self._log(f"ECO -- economic calendar  [{src}]\n" + "\n".join(lines))
                return
            if parts[0] == "BT":
                self._hide_chart()
                self._hide_world()
                await self._cmd_backtest(parts[1:])
                return
            if parts[0] in ("ANR", "HCP"):
                # Bare function: current ticker, header set to match.
                self._hide_chart()
                self._hide_world()
                self._set_header_ticker(self.ticker)
                if parts[0] == "ANR":
                    await self._cmd_anr(self.ticker)
                else:
                    await self._cmd_hcp(self.ticker)
                return
            # <TICKER> <FUNCTION>: validate ticker and function
            # BEFORE mutating header/ticker state.
            ticker = parts[0]
            fn = parts[1] if len(parts) > 1 else "GP"
            known = (
                "GP",
                "GF",
                "KPI",
                "VAL",
                "DES",
                "FA",
                "CN",
                "ANR",
                "HCP",
            )
            if not _valid_ticker(ticker):
                self._log(f"Invalid ticker {ticker!r}. Type HELP.")
                return
            if fn not in known:
                self._log(f"Unknown function '{fn}' for {ticker}. Type HELP.")
                return
            self._hide_world()
            if fn in ("GP", "GF", "KPI", "VAL"):
                self._hide_chart()  # never leave the prior chart up
            else:
                self._hide_chart()
            self.ticker = ticker
            self._set_header_ticker(ticker)
            if fn == "GP":
                await self._cmd_chart(ticker)
            elif fn == "GF":
                await self._cmd_fundamentals(ticker)
            elif fn == "KPI":
                tab = parts[2].lower() if len(parts) > 2 else "fundamentals"
                tab = "metrics" if tab.startswith("met") else "fundamentals"
                await self._cmd_kpi(ticker, tab=tab)
            elif fn == "VAL":
                await self._cmd_kpi(ticker, tab="metrics")
            elif fn == "DES":
                await self._cmd_des(ticker)
            elif fn == "FA":
                await self._cmd_fa(ticker)
            elif fn == "CN":
                await self._cmd_news(ticker)
            elif fn == "ANR":
                await self._cmd_anr(ticker)
            elif fn == "HCP":
                await self._cmd_hcp(ticker)
        except Exception as e:
            self._log(f"Command failed ({type(e).__name__}: {e}). Type HELP.")
        finally:
            _CMD_GEN.reset(token)

    async def _cmd_chart(self, ticker: str):
        # 5y so weekly MACD / 52w high have real history; the candle
        # chart itself still shows the last 60 sessions.
        df, quote = await asyncio.gather(
            asyncio.to_thread(_yf_history, ticker, "5y", "1d"),
            asyncio.to_thread(_quote, ticker),
        )
        if df.empty:
            self._hide_chart()
            self._log(f"GP {ticker}: no price data. Source: {df.attrs.get('source', 'unknown')}")
            return
        close = df["Close"].dropna()
        price, prev, chg, src = quote
        tech = compute_technicals(df)
        png = _unique_png(ticker, "gp")
        try:
            SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
            await asyncio.to_thread(render_gp_chart, ticker, df, png)
            chart_ok = True
        except Exception as e:
            self._hide_chart()
            self._log(f"GP {ticker}: chart render failed ({e}); no ASCII fallback is used.")
            chart_ok = False
        head = Text()
        head.append(f"GP {ticker}", style=f"bold {YELLOW}")
        head.append("  --  ", style=WHITE)
        head.append(f"{close.iloc[-1]:,.2f}", style=YELLOW)
        head.append(f"  chg {_pct(chg)}", style=_chg_style(chg))
        head.append(
            f"  [{src}]  chart {close.index[-60].date() if len(close) >= 60 else close.index[0].date()}"
            f" to {close.index[-1].date()} (technicals on {len(close)} bars)\n",
            style=MUTED,
        )
        self._log(head)
        if chart_ok:
            cap = Text()
            cap.append(f"{ticker} GP daily candles", style=f"bold {YELLOW}")
            cap.append(
                f"  {close.index[-60].date() if len(close) >= 60 else close.index[0].date()}"
                f" to {close.index[-1].date()}  [{src}]\n",
                style=WHITE,
            )
            cap.append("\u25a0 SMA20  ", style=YELLOW)
            cap.append("\u25a0 SMA50  ", style=BLUE)
            cap.append("\u25a0 SMA200  ", style=ORANGE)
            cap.append(f"last {close.iloc[-1]:,.2f}  chg {_pct(chg)}", style=WHITE)
            shown = await self._show_rendered(
                png, cap, 32, lambda out: render_gp_chart(ticker, df, out, tui=True)
            )
            self._log(f"Chart PNG: {png}" + ("" if shown else "  (open it to view full-res)"))
        if tech.get("error"):
            self._log("Technicals: " + tech["error"])
        else:
            self._log(technicals_text(tech))

    async def _cmd_fundamentals(self, ticker: str):
        data = await asyncio.to_thread(fetch_financials, ticker)
        info = await asyncio.to_thread(fetch_description, ticker)
        png = _unique_png(ticker, "gf")
        try:
            SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
            _, table = await asyncio.to_thread(render_gf_chart, ticker, data, png)
            chart_ok = True
        except Exception as e:
            self._hide_chart()
            self._log(f"GF {ticker}: chart render failed ({e}); no ASCII fallback is used.")
            chart_ok = False
            table = []
        # yfinance financials carry no EPS series for this ticker, so the
        # chart has none; trailing EPS (a single current value) is shown
        # as a point-in-time figure instead, labelled as such.
        trailing_eps = _fnum(info.get("trailingEps"))
        if trailing_eps is not None:
            table.append(f"  Trailing EPS {trailing_eps:.2f} (current, yfinance info)")
        if chart_ok:
            head = Text()
            head.append(f"GF {ticker}", style=f"bold {YELLOW}")
            head.append(f"  --  fundamentals graph  [{data['source']}]\n", style=WHITE)
            self._log(head)
            cap = Text()
            cap.append(f"{ticker} GF fundamentals", style=f"bold {YELLOW}")
            cap.append(f"  [{data['source']}]\n", style=WHITE)
            cap.append("\u25a0 Revenue  ", style=BLUE)
            cap.append("\u25a0 Net income  ", style=GREEN)
            cap.append("\u25a0 Net margin  ", style=WHITE)
            cap.append("\u25a0 Gross margin  ", style=ORANGE)
            cap.append("\u25a0 Diluted EPS", style=YELLOW)
            if table:
                cap.append("\n" + "   ".join(t.strip() for t in table[:3]), style=WHITE)
            shown = await self._show_rendered(
                png, cap, 32, lambda out: render_gf_chart(ticker, data, out, tui=True)
            )
            self._log(f"Chart PNG: {png}" + ("" if shown else "  (open it to view full-res)"))
            self._log_lines(table)

    async def _cmd_kpi(self, ticker: str, tab: str = "fundamentals"):
        self._log(f"KPI {ticker} {tab} tab -- Fundamentals | Metrics (SEC EDGAR XBRL + MD&A)...")
        data, fc_data = await asyncio.gather(
            asyncio.to_thread(fetch_kpi, ticker),
            asyncio.to_thread(fetch_fiscal, ticker),
        )
        series = data.get("series", [])
        if not series and not fc_data:
            self._hide_chart()
            self._log(f"KPI {ticker}: no company metrics returned.")
            return
        png = _unique_png(ticker, "kpi")
        fiscal_lines = []
        try:
            SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
            _, fiscal_lines = await asyncio.to_thread(
                render_kpi_screen, ticker, series, fc_data, png, tab=tab
            )
            chart_ok = True
        except Exception as e:
            self._hide_chart()
            self._log(f"KPI {ticker}: chart render failed ({e}); no ASCII fallback is used.")
            chart_ok = False
        head = Text()
        head.append(f"KPI {ticker}", style=f"bold {YELLOW}")
        head.append(
            "  [Fundamentals]  Metrics\n"
            if tab == "fundamentals"
            else "  Fundamentals  [Metrics]\n",
            style=WHITE,
        )
        if data.get("generic"):
            head.append(
                "  (no curated XBRL metrics for this ticker: showing largest financial items)\n",
                style=MUTED,
            )
        self._log(head)
        # Native text panels in the TUI: half-cell image panels were
        # unreadable pixel blocks. PNG still written for full-res.
        self._hide_chart()
        try:
            term_w = self.size.width or 200
            panel_w = max(60, (term_w - 8) // 2)
            panel_lines = kpi_text_panels(series, fc_data, tab, width=panel_w)
        except Exception as e:
            panel_lines = [f"  (text panels failed: {e})"]
        self._log_lines(panel_lines)
        if chart_ok:
            self._log(f"Chart PNG: {png}  (open it to view full-res)")
        lines = [f"KPI {ticker} -- latest values"]
        for s in series:
            pts = [(_dt.date.fromisoformat(e), v) for e, v in s["points"]]
            yoy = _kpi_yoy(pts, s["period"])
            yoy_s = f"{yoy:+.1f}% YoY" if yoy is not None else "YoY n/a"
            derived_s = (
                ", latest derived Q4" if str(pts[-1][0]) in (s.get("derived_points") or []) else ""
            )
            marker = " *" if s.get("note") else ""
            lines.append(
                f"  {s['label'] + marker:<42}{_fmt_kpi_value(pts[-1][1], s['fmt']):>12}"
                f"  ({yoy_s}, {s['period']}, {pts[-1][0]}{derived_s})  [{s['source']}]"
            )
        for s in series:
            if s.get("note"):
                lines.append(f"  {s['label']}: {s['note']}")
        self._log_lines(lines)
        if fiscal_lines:
            self._log_lines([f"KPI {ticker} {tab} -- fiscal cards"] + fiscal_lines)
        if data.get("partial"):
            self._log("  Note: KPI fetch was partial; result cached only briefly.")
        omitted = data.get("omitted", [])
        if omitted:
            self._log_lines(
                ["  Omitted (no data in SEC EDGAR XBRL / yfinance, not invented):"]
                + [f"  - {o}" for o in omitted]
            )

    async def _cmd_des(self, ticker: str):
        # Independent fetches concurrently; short blocks render even
        # when yfinance info is empty.
        info, si, sv, fye, quote = await asyncio.gather(
            asyncio.to_thread(fetch_description, ticker),
            asyncio.to_thread(fetch_short_interest, ticker),
            asyncio.to_thread(fetch_short_volume, ticker),
            asyncio.to_thread(_fiscal_year_end, ticker),
            asyncio.to_thread(_quote, ticker),
        )
        price, prev, chg, _ = quote
        t = Text()
        # --- security header (same as CN) ---
        name = info.get("longName") or info.get("shortName") or ticker
        exch = info.get("exchange") or ""
        t.append(f"{ticker} ", style=f"bold {YELLOW}")
        t.append(f"{exch} ", style=WHITE)
        t.append(f"{name}\n", style=WHITE)
        if price is not None:
            t.append(f"{price:,.2f}", style=YELLOW)
            if prev:
                t.append(f"  {price - prev:+,.2f} ({_pct(chg)})", style=_chg_style(chg))
            vol = info.get("regularMarketVolume")
            o, h, low = info.get("open"), info.get("dayHigh"), info.get("dayLow")
            t.append(
                f"  Vol {_fmt_num(vol)}"
                f"  O {_money(o)}  H {_money(h)}  L {_money(low)}"
                f"  At {_dt.datetime.now(ZoneInfo('America/New_York')):%H:%M} ET\n",
                style=WHITE,
            )
        else:
            t.append("  (no quote available)\n", style=MUTED)
        # --- description ---
        t.append("\nDESCRIPTION\n", style=f"bold {YELLOW}")
        t.append(
            str(info.get("longBusinessSummary") or "No description returned.") + "\n",
            style=WHITE,
        )

        def _line(label, value):
            t.append(f"  {label:<22}", style=WHITE)
            t.append(f"{value}\n", style=WHITE)

        def _num_field(key, fmt="{:,.0f}"):
            v = _fnum(info.get(key))
            return fmt.format(v) if v is not None else "n/a"

        # --- company information ---
        t.append("\nCOMPANY INFORMATION\n", style=f"bold {YELLOW}")
        addr = ", ".join(
            str(info.get(k)) for k in ("address1", "city", "state", "zip", "country") if info.get(k)
        )
        _line("Address", addr or "n/a")
        _line("Phone", info.get("phone", "n/a"))
        _line("Website", info.get("website", "n/a"))
        _line("Employees", _num_field("fullTimeEmployees"))
        _line("Sector", info.get("sector", "n/a"))
        _line("Industry", info.get("industry", "n/a"))
        _line("Country", info.get("country", "n/a"))
        _line("Fiscal year end", fye or "n/a")
        if info.get("founded"):
            _line("Founded", info["founded"])
        # --- market data ---
        t.append("\nMARKET DATA\n", style=f"bold {YELLOW}")
        _line("Market cap", _fmt_num(info.get("marketCap"), 2))
        _line("Shares outstanding", _num_field("sharesOutstanding"))
        _line("Float", _num_field("floatShares"))
        _line(
            "52-week high / low",
            f"{_money(info.get('fiftyTwoWeekHigh'))} / {_money(info.get('fiftyTwoWeekLow'))}",
        )
        beta = _fnum(info.get("beta"))
        _line("Beta", f"{beta:.2f}" if beta is not None else "n/a")
        dy = _fnum(info.get("dividendYield"))
        _line("Dividend yield", f"{dy * 100:.2f}%" if dy is not None else "n/a")
        tpe = _fnum(info.get("trailingPE"))
        _line("Trailing P/E", f"{tpe:.2f}" if tpe is not None else "n/a")
        fpe = _fnum(info.get("forwardPE"))
        _line("Forward P/E", f"{fpe:.2f}" if fpe is not None else "n/a")
        _line("Average volume", _fmt_num(info.get("averageVolume")))
        # --- short interest (Nasdaq, twice-monthly settlements, ~2w lag) ---
        t.append("\nSHORT INTEREST\n", style=f"bold {YELLOW}")
        if si is not None:
            latest, prior = si["latest"], si["prior"]
            interest = latest["interest"]
            _line("Shares short", f"{interest:,}")
            float_sh = _fnum(info.get("floatShares"))
            spf = _fnum(info.get("shortPercentOfFloat"))
            if float_sh:
                _line(
                    "% of float",
                    f"{interest / float_sh * 100:.2f}%  (settlement-date interest / "
                    "current yfinance floatShares, mixed dates)",
                )
            elif spf is not None:
                spf_pct = spf * 100 if spf <= 1 else spf
                _line("% of float", f"{spf_pct:.2f}%  (yfinance, date unknown)")
            if latest["days_to_cover"] is not None:
                _line("Days to cover", f"{latest['days_to_cover']:.1f}")
            if latest["avg_daily_volume"] is not None:
                _line("Avg daily volume", f"{latest['avg_daily_volume']:,}")
            if prior is not None and prior["interest"]:
                chg_pct = (interest / prior["interest"] - 1) * 100
                _line(
                    "Prior settlement",
                    f"{prior['settlement_date']}: {prior['interest']:,}  ({chg_pct:+.1f}%)",
                )
            t.append(
                f"  [Nasdaq, settlement {latest['settlement_date']}, twice-monthly, "
                "lags ~2 weeks, not live]\n",
                style=MUTED,
            )
        elif _fnum(info.get("sharesShort")) is not None:
            # Fallback only: yfinance exposes no settlement date.
            shares_short = int(_fnum(info["sharesShort"]))
            _line("Shares short", f"{shares_short:,}  (yfinance)")
            spf = _fnum(info.get("shortPercentOfFloat"))
            if spf is not None:
                _line("% of float", f"{(spf * 100 if spf <= 1 else spf):.2f}%  (yfinance)")
            sr = _fnum(info.get("shortRatio"))
            if sr is not None:
                _line("Days to cover", f"{sr:.2f}  (yfinance)")
            prior_v = _fnum(info.get("sharesShortPriorMonth"))
            if prior_v:
                prior = int(prior_v)
                chg_pct = (shares_short / prior - 1) * 100
                _line("Prior month", f"{prior:,}  ({chg_pct:+.1f}%)")
            t.append("  [yfinance fallback, settlement date unknown]\n", style=MUTED)
        else:
            t.append(
                "  Short interest unavailable (Nasdaq API failed, no yfinance data).\n", style=MUTED
            )
        # --- short volume (FINRA daily file, 1-day lag flow data) ---
        t.append("\nSHORT VOLUME (DAILY)\n", style=f"bold {YELLOW}")
        if sv is not None:
            _line("Short volume", f"{sv['short_volume']:,.0f}")
            _line("Short exempt volume", f"{sv['short_exempt_volume']:,.0f}")
            _line("Total volume", f"{sv['total_volume']:,.0f}")
            pct = sv.get("short_pct")
            _line(
                "Short % of volume", f"{pct:.1f}%" if pct is not None else "n/a (zero total volume)"
            )
            t.append(
                f"  [FINRA daily short sale file, {sv['file_date']}, 1-day-lag flow data "
                "(shares shorted that day), not the outstanding short position]\n",
                style=MUTED,
            )
        else:
            t.append(
                "  Daily short volume unavailable (FINRA file not found in the last 10 days).\n",
                style=MUTED,
            )
        self._log(t)
        self._log(
            self._suggested_functions(
                [
                    ("GP", "Price chart with candles + technicals"),
                    ("GF", "Fundamentals graph"),
                    ("KPI", "Company-specific metrics"),
                    ("KPI METRICS", "KPI Metrics tab"),
                    ("FA", "Financials: income / balance / cash flow"),
                    ("CN", "Company news, Bloomberg CN layout"),
                    ("ANR", "Get analyst recommendations & ratings"),
                    ("HCP", "Follow a security's daily price changes"),
                ]
            )
        )

    async def _cmd_fa(self, ticker: str):
        data = await asyncio.to_thread(fetch_financials, ticker)
        lines = [f"FA {ticker} -- annual financials [{data['source']}]"]
        for label, frame in (
            ("Income statement", data["income"]),
            ("Balance sheet", data["balance"]),
            ("Cash flow", data["cashflow"]),
        ):
            lines.append(f"\n-- {label} --")
            if frame is None or (hasattr(frame, "empty") and frame.empty):
                lines.append("  (no data returned)")
                continue
            try:
                txt = frame.to_string()
            except Exception:
                txt = str(frame)
            lines.append(txt)
        self._log("\n".join(lines))

    async def _cmd_news(self, ticker: str):
        (items, src), info, quote = await asyncio.gather(
            asyncio.to_thread(fetch_news, ticker),
            asyncio.to_thread(fetch_description, ticker),
            asyncio.to_thread(_quote, ticker),
        )
        price, prev, chg, _ = quote
        # --- security header (Bloomberg CN top line) ---
        head = Text()
        name = info.get("longName") or info.get("shortName") or ticker
        exch = info.get("exchange") or ""
        head.append(f"{ticker} ", style=f"bold {YELLOW}")
        head.append(f"{exch} ", style=WHITE)
        head.append(f"{name}\n", style=WHITE)
        if price is not None:
            head.append(f"{price:,.2f}", style=YELLOW)
            head.append(f"  {_pct(chg)}", style=_chg_style(chg))
            vol = info.get("regularMarketVolume")
            o, h, low = info.get("open"), info.get("dayHigh"), info.get("dayLow")
            head.append(
                f"  Vol {_fmt_num(vol)}"
                f"  O {_money(o)}  H {_money(h)}  L {_money(low)}"
                f"  At {_dt.datetime.now(ZoneInfo('America/New_York')):%H:%M} ET\n",
                style=WHITE,
            )
        else:
            head.append("  (no quote available)\n", style=MUTED)
        # --- tabs row ---
        tabs = Text()
        tabs.append(" Search News ", style=f"black on {BLUE}")
        for tab in (" Actions ", " Custom Searches ", " Translate ", " Key Themes "):
            tabs.append(tab, style=WHITE)
        tabs.append("\n", style=WHITE)
        # --- "See What's New in CN" box ---
        box = Text()
        box.append("See What's New in CN", style=f"bold {YELLOW}")
        box.append("  --  top stories first, then everything in time order\n", style=MUTED)
        self._log(head)
        self._log(tabs)
        self._log(box)
        if not items:
            self._log(f"CN {ticker}: no headlines returned [{src}].")
            self._log(self._suggested_functions())
            return
        # Top Ranked = first 4 in Yahoo's relevance order; Time Ordered = all by time.
        ranked = items[:4]
        ordered = sorted(
            items,
            key=lambda it: it["pub"] or _dt.datetime.min.replace(tzinfo=ZoneInfo("UTC")),
            reverse=True,
        )
        self._log(self._news_section(f"CN {ticker} -- Top Ranked News  [{src}]", ranked, start=1))
        self._log(
            self._news_section(f"CN {ticker} -- Time Ordered News  [{src}]", ordered, start=1)
        )
        self._log(self._suggested_functions())

    def _news_section(self, title: str, items: list[dict], start: int = 1) -> Text:
        """Numbered news rows: orange headline, white source code + time
        right-aligned. Width 118 (pilot screen), headlines wrap."""
        width = 118
        t = Text()
        t.append(title + "\n", style=f"bold {YELLOW}")
        for i, it in enumerate(items, start):
            code = _provider_code(it.get("publisher") or "")
            pub = it.get("pub")
            if pub is None:
                when = "--:--"
            elif it.get("date_only"):
                when = pub.strftime("%Y-%m-%d")  # filing date, no invented time
            else:
                when = pub.strftime("%H:%M")
            tag = "[Filing] " if it.get("kind") == "filing" else ""
            prefix = f"{i}) "
            right = f"{code} {when}"
            avail = width - len(prefix) - len(right) - 1
            headline = tag + it["title"]
            chunks = [headline[j : j + avail] for j in range(0, len(headline), avail)] or [""]
            for j, chunk in enumerate(chunks):
                if j == 0:
                    t.append(prefix, style=WHITE)
                    t.append(chunk, style=ORANGE)
                    pad = avail - len(chunk)
                    t.append(" " * (pad + 1), style=WHITE)
                    t.append(right + "\n", style=WHITE)
                else:
                    t.append(" " * len(prefix), style=WHITE)
                    t.append(chunk + "\n", style=ORANGE)
            if it.get("link"):
                t.append(" " * len(prefix) + it["link"] + "\n", style=MUTED)
        return t

    def _suggested_functions(self, items=None) -> Text:
        """Suggested Functions footer (CN style). Default is the CN pair;
        DES passes the full list."""
        if items is None:
            items = [
                ("ANR", "Get analyst recommendations & ratings"),
                ("HCP", "Follow a security's daily price changes"),
            ]
        t = Text()
        t.append("Suggested Functions\n", style=f"bold {YELLOW}")
        for code, desc in items:
            t.append(f"  {code}  ", style=f"bold {BLUE}")
            t.append(f"{desc}\n", style=WHITE)
        return t

    async def _cmd_anr(self, ticker: str):
        info = await asyncio.to_thread(fetch_description, ticker)
        rec = await asyncio.to_thread(fetch_recommendations, ticker)
        t = Text()
        t.append(f"ANR {ticker}", style=f"bold {YELLOW}")
        t.append("  --  analyst recommendations & ratings\n", style=WHITE)
        mean = _fnum(info.get("recommendationMean"))
        key = info.get("recommendationKey")
        n_an = _fnum(info.get("numberOfAnalystOpinions"))
        n_an = int(n_an) if n_an is not None else None
        if mean is not None:
            t.append(
                f"  Mean recommendation: {mean:.2f} ({key or 'n/a'})"
                f"  across {n_an or 'n/a'} analysts\n",
                style=WHITE,
            )
            t.append("  (1 = strong buy, 5 = strong sell; lower is more bullish)\n", style=MUTED)
        if rec is None or rec.empty:
            t.append("  No recommendation trend returned by yfinance.\n", style=MUTED)
            self._log(t)
            return
        t.append(
            f"  {'Period':<8}{'StrongBuy':>10}{'Buy':>6}{'Hold':>6}{'Sell':>6}{'StrongSell':>11}\n",
            style=WHITE,
        )

        def _count(row, key):
            v = _fnum(row.get(key))
            return f"{int(v)}" if v is not None else "n/a"  # missing is n/a, never 0

        for _, row in rec.tail(4).iterrows():
            t.append(
                f"  {str(row.get('period', '')):<8}"
                f"{_count(row, 'strongBuy'):>10}"
                f"{_count(row, 'buy'):>6}"
                f"{_count(row, 'hold'):>6}"
                f"{_count(row, 'sell'):>6}"
                f"{_count(row, 'strongSell'):>11}\n",
                style=WHITE,
            )
        self._log(t)

    async def _cmd_hcp(self, ticker: str):
        df = await asyncio.to_thread(_yf_history, ticker, "1mo", "1d")
        if df.empty:
            self._log(f"HCP {ticker}: no price data.")
            return
        close = df["Close"].dropna()
        t = Text()
        t.append(f"HCP {ticker}", style=f"bold {YELLOW}")
        t.append("  --  daily price changes, last 10 sessions\n", style=WHITE)
        t.append(f"  {'Date':<12}{'Close':>10}{'Chg':>9}{'Chg %':>9}\n", style=WHITE)
        prev = None
        for date, price in close.tail(11).items():
            price = _fnum(price)
            if price is None:
                continue
            if prev is None:
                prev = price
                continue
            chg = price - prev
            pct = chg / prev * 100 if prev else None
            t.append(f"  {str(date.date()):<12}", style=WHITE)
            t.append(f"{price:>10,.2f}", style=WHITE)
            t.append(f"{chg:>+10,.2f}", style=_chg_style(chg))
            t.append(
                f"{pct:>+9.2f}%\n" if pct is not None else "      n/a\n", style=_chg_style(pct)
            )
            prev = price
        self._log(t)

    async def _cmd_backtest(self, args: list[str]):
        # Exact shape only: BT <TICKER> SMA <fast> <slow>
        usage = "BT usage: BT <TICKER> SMA <fast> <slow>   e.g. BT NVDA SMA 50 200"
        if len(args) != 4 or args[1] != "SMA":
            self._log(usage)
            return
        ticker = args[0]
        if not _valid_ticker(ticker):
            self._log(f"BT: invalid ticker {ticker!r}. {usage}")
            return
        try:
            fast, slow = int(args[2]), int(args[3])
        except ValueError:
            self._log(usage)
            return
        if not (1 <= fast < slow):
            self._log(f"BT: need 1 <= fast < slow (got {fast}/{slow}). {usage}")
            return
        self._log(
            f"BT {ticker} SMA {fast} {slow} -- running (requested 10y, "
            "0.2%/side costs, signal close t filled at open t+1, "
            "last 30% of evaluated period OOS)..."
        )
        res = await asyncio.to_thread(backtest_sma, ticker, fast, slow)
        if "error" in res:
            self._log("BT error: " + res["error"])
            return

        def fmt(m):
            def pct(v):
                return f"{v:+.2%}" if _fnum(v) is not None else "n/a"

            sharpe = f"{m['sharpe']:.2f}" if _fnum(m["sharpe"]) is not None else "n/a"
            return (
                f"CAGR {pct(m['cagr'])}  MDD {pct(m['mdd'])}  "
                f"Sharpe {sharpe}  TotRet {pct(m['total_return'])}"
            )

        lines = [
            f"BT {ticker} SMA {fast}/{slow}  {res['start']} to {res['end']}  "
            f"({res['actual_years']:.1f}y actual span, {res['bars']} evaluated bars "
            f"after {res['warmup_bars']}-bar warmup, {res['n_trades']} trades "
            f"[{res['trades_definition']}], OOS from {res['split_date']} "
            f"(base {res['oos_base_date']}), source: {res['source']})",
            f"  Fill: {res['fill']}; returns: {res['price_series']}; "
            f"cost {res['cost_per_side']:.2%}/side both strategies, forced final close",
            "IN-SAMPLE (first 70% of evaluated period):",
            f"  Rule:     {fmt(res['in_sample']['rule'])}",
            f"  Buy&Hold: {fmt(res['in_sample']['buy_hold'])}",
            "OUT-OF-SAMPLE (last 30%, boundary return+cost included):",
            f"  Rule:     {fmt(res['out_of_sample']['rule'])}",
            f"  Buy&Hold: {fmt(res['out_of_sample']['buy_hold'])}",
        ]
        self._log("\n".join(lines))


def market_status(now: _dt.datetime | None = None) -> str:
    """US market open? NYSE 9:30-16:00 Mon-Fri US/Eastern,
    holiday-agnostic (early-close days still show OPEN). A tz-aware
    `now` in any zone is converted to ET; a naive `now` is read as
    ET wall time."""
    et = ZoneInfo("America/New_York")
    now = now or _dt.datetime.now(et)
    if now.tzinfo is not None:
        now = now.astimezone(et)
    if now.weekday() < 5 and _dt.time(9, 30) <= now.time() < _dt.time(16, 0):
        return "US MARKET OPEN"
    return "US MARKET CLOSED"


def main():
    app = TerminalApp()
    app.run()


if __name__ == "__main__":
    main()
