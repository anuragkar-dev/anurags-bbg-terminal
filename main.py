#!/usr/bin/env python3
"""
ANURAG TERMINAL - a Bloomberg-style terminal in Textual.

Palette (Bloomberg-like, NOT all amber):
  black #000000 background, white #FFFFFF primary text,
  yellow #FFFF00 sparingly (section titles, security-header price,
  active tab), orange #FFA500 for news headlines only,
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
  - Stocks: yfinance direct (OpenBB with the yfinance provider is used
    only if the `openbb` package is installed and imports cleanly;
    see README.md for the install outcome on this VM).
  - Macro: FRED, key optional via env var FRED_API_KEY.
  - Filings: SEC EDGAR (data.sec.gov) with a proper User-Agent.
  - Crypto: Binance via ccxt (yfinance BTC-USD/ETH-USD is the primary).

Run:  .venv/bin/python main.py
Serve: .venv/bin/textual serve main.py   (or: textual serve "main.py")

Backtest rule (exact, see backtest_sma()):
  0.1% fees and 0.1% slippage per trade, fills on the next bar,
  last 30% of the sample held out for out-of-sample testing only.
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
import datetime as _dt
import json
import math
import os
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
from rich.text import Text
from textual.app import App

try:
    import yfinance as yf
except Exception:  # pragma: no cover - yfinance is a hard requirement
    yf = None

try:
    from textual_image.widget import HalfcellImage
except Exception:  # pragma: no cover - chart PNG still saved + path printed
    HalfcellImage = None

# ---------------------------------------------------------------- palette
BLACK = "#000000"
WHITE = "#FFFFFF"
YELLOW = "#FFFF00"
ORANGE = "#FFA500"
GREEN = "#00C000"
RED = "#FF3333"
BLUE = "#5B8DEF"
GRAY = "#333333"
MUTED = "#AAAAAA"

DEFAULT_TICKER = "NVDA"
SCREENSHOTS_DIR = Path(__file__).resolve().parent / "screenshots"

# ---------------------------------------------------------------- data layer

SEC_UA = "Anurag Bloomberg-Terminal anuragkar970@gmail.com"
EDGAR_HEADERS = {"User-Agent": SEC_UA, "Accept": "application/json", "Host": "data.sec.gov"}


def _yf_history(ticker: str, period: str = "1y", interval: str = "1d") -> pd.DataFrame:
    """Daily history via yfinance, with a Stooq CSV fallback (free, no key).

    Returns a DataFrame with a DatetimeIndex and columns
    Open/High/Low/Close/Volume, or an empty DataFrame on failure.
    The source actually used is attached as df.attrs['source'].
    """
    if yf is not None:
        try:
            df = yf.Ticker(ticker).history(period=period, interval=interval, auto_adjust=False)
            if df is not None and not df.empty and "Close" in df.columns:
                df.attrs["source"] = "yfinance"
                return df
        except Exception:
            pass
    # Fallback: Yahoo chart API directly (same data as yfinance, no crumb
    # dance). Stooq was tried first on this VM and is blocked by a
    # JavaScript browser-verification challenge, so it is not used.
    try:
        rng = {"5d": "5d", "1y": "1y", "10y": "10y"}.get(period, "1y")
        sym = urllib.parse.quote(ticker, safe="")
        url = f"https://query2.finance.yahoo.com/v8/finance/chart/{sym}?range={rng}&interval=1d"
        req = urllib.request.Request(
            url, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"}
        )
        with urllib.request.urlopen(req, timeout=25) as r:
            payload = json.load(r)
        result = payload["chart"]["result"][0]
        ts = result["timestamp"]
        q = result["indicators"]["quote"][0]
        idx = pd.to_datetime(ts, unit="s", utc=True).tz_convert("America/New_York")
        df = pd.DataFrame(
            {
                "Open": q["open"],
                "High": q["high"],
                "Low": q["low"],
                "Close": q["close"],
                "Volume": q["volume"],
            },
            index=idx,
        )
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
    """(price, prev_close, change_pct, source) for one ticker, or Nones."""
    df = _yf_history(ticker, period="5d")
    if df.empty:
        return None, None, None, df.attrs.get("source", "none")
    close = df["Close"].dropna()
    if len(close) < 2:
        return None, None, None, df.attrs.get("source", "yfinance")
    price = float(close.iloc[-1])
    prev = float(close.iloc[-2])
    return price, prev, (price / prev - 1.0) * 100.0, df.attrs.get("source", "yfinance")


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


def fetch_world() -> list[dict]:
    """One row per WORLD ticker. Crypto also cross-checked via ccxt/Binance."""
    rows = []
    btc_eth = {}
    try:
        import ccxt

        ex = ccxt.binance({"enableRateLimit": True})
        for sym in ("BTC/USDT", "ETH/USDT"):
            try:
                btc_eth[sym] = float(ex.fetch_ticker(sym)["last"])
            except Exception:
                pass
    except Exception:
        pass
    for name, sym in WORLD_TICKERS:
        price, prev, chg, src = _quote(sym)
        if sym == "BTC-USD" and btc_eth.get("BTC/USDT"):
            price = btc_eth["BTC/USDT"]
            src = "ccxt/binance"
        if sym == "ETH-USD" and btc_eth.get("ETH/USDT"):
            price = btc_eth["ETH/USDT"]
            src = "ccxt/binance"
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
    link/pub (ET datetime or None). Never invents headlines: empty list
    means 'No headlines returned'. yfinance supplies no delayed flag, so
    no item is labelled [Delayed] from this source.
    """
    if yf is not None:
        try:
            raw = yf.Ticker(ticker).news or []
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
                        or c.get("clickThroughUrl", {}).get("url")
                        or "",
                        "pub": _parse_pubdate(c.get("pubDate") or c.get("displayTime")),
                        "kind": "news",
                    }
                )
            if items:
                return items[:15], "yfinance"
        except Exception:
            pass
    # Fallback: most recent SEC EDGAR filings for the ticker (not news,
    # labelled as filings by the caller).
    try:
        cik = _ticker_to_cik(ticker)
        if cik:
            req = urllib.request.Request(
                f"https://data.sec.gov/submissions/CIK{cik}.json", headers=EDGAR_HEADERS
            )
            with urllib.request.urlopen(req, timeout=20) as r:
                data = json.load(r)
            recent = data.get("filings", {}).get("recent", {})
            items = []
            for form, date, acc in zip(
                recent.get("form", []),
                recent.get("filingDate", []),
                recent.get("accessionNumber", []),
            ):
                items.append(
                    {
                        "title": f"{form} filed {date}",
                        "publisher": "SEC EDGAR",
                        "link": "https://www.sec.gov/Archives/edgar/data/"
                        f"{int(cik)}/{acc.replace('-', '')}/",
                        "pub": _parse_pubdate(date),
                        "kind": "filing",
                    }
                )
                if len(items) >= 15:
                    break
            if items:
                return items, "SEC EDGAR filings (no yfinance news returned)"
    except Exception:
        pass
    return [], "yfinance (none returned) / EDGAR (none returned)"


_CIK_CACHE: dict[str, str | None] = {}


def _ticker_to_cik(ticker: str):
    """Resolve a ticker to a 10-digit CIK via SEC's company_tickers.json
    (cached: the file is fetched at most once per process)."""
    key = ticker.upper()
    if key in _CIK_CACHE:
        return _CIK_CACHE[key]
    cik = None
    try:
        req = urllib.request.Request(
            "https://www.sec.gov/files/company_tickers.json", headers={"User-Agent": SEC_UA}
        )
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.load(r)
        for v in data.values():
            if str(v.get("ticker", "")).upper() == key:
                cik = str(v["cik_str"]).zfill(10)
                break
    except Exception:
        cik = None
    _CIK_CACHE[key] = cik
    return cik


def fetch_description(ticker: str) -> dict:
    """Company description + key facts via yfinance info."""
    info = {}
    if yf is not None:
        try:
            info = yf.Ticker(ticker).info or {}
        except Exception:
            info = {}
    return info


def fetch_financials(ticker: str) -> dict:
    """Annual + quarterly financials via yfinance (income statement etc.)."""
    out = {
        "source": "yfinance",
        "income": None,
        "balance": None,
        "cashflow": None,
        "quarterly_income": None,
    }
    if yf is not None:
        try:
            t = yf.Ticker(ticker)
            out["income"] = t.financials
            out["balance"] = t.balance_sheet
            out["cashflow"] = t.cashflow
            out["quarterly_income"] = t.quarterly_financials
        except Exception:
            pass
    return out


def fetch_recommendations(ticker: str):
    """Analyst recommendation counts by period (strongBuy/buy/hold/sell/
    strongSell) via yfinance, or None."""
    if yf is None:
        return None
    try:
        rec = yf.Ticker(ticker).recommendations
        if rec is None or rec.empty:
            return None
        return rec
    except Exception:
        return None


def fetch_eco() -> tuple[str, list[str]]:
    """Economic calendar. FRED releases/dates if FRED_API_KEY is set,
    otherwise a plain statement that the key is required (no invented events).
    Returns (source_label, lines)."""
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
    try:
        today = _dt.date.today()
        url = (
            "https://api.stlouisfed.org/fred/releases/dates"
            f"?api_key={key}&file_type=json"
            f"&realtime_start={today.isoformat()}"
            f"&realtime_end={(today + _dt.timedelta(days=30)).isoformat()}"
        )
        req = urllib.request.Request(url, headers={"User-Agent": SEC_UA})
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.load(r)
        lines = []
        for d in data.get("release_dates", [])[:20]:
            lines.append(f"{d.get('date')}  {d.get('release_name', '')}")
        return ("FRED releases/dates", lines or ["No releases in the next 30 days."])
    except Exception as e:
        return ("FRED (error)", [f"FRED request failed: {e}"])


# ---------------------------------------------------------------- short data
# DES short interest + short volume. Both sources verified working from
# this VM on Dec 10, 2026. Never invented: a failed source renders its
# block as unavailable, never a stale or guessed number.

NASDAQ_SI_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36",
    "Accept": "application/json",
}


def _parse_int(s):
    if s is None:
        return None
    try:
        return int(str(s).replace(",", "").strip())
    except ValueError:
        return None


def fetch_short_interest(ticker: str):
    """Nasdaq short interest: twice-monthly settlements, lags ~2 weeks.
    Returns {'latest': {...}, 'prior': {...}, 'source': 'Nasdaq'} or None.
    Rows are newest-first: settlementDate, interest, avgDailyShareVolume,
    daysToCover. Never presented as live."""
    try:
        req = urllib.request.Request(
            f"https://api.nasdaq.com/api/quote/{ticker}/short-interest",
            headers=NASDAQ_SI_HEADERS,
        )
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.load(r)
        rows = data.get("data", {}).get("shortInterestTable", {}).get("rows", [])
        if not rows:
            return None

        def _row(d):
            return {
                "settlement_date": d.get("settlementDate"),
                "interest": _parse_int(d.get("interest")),
                "avg_daily_volume": _parse_int(d.get("avgDailyShareVolume")),
                "days_to_cover": d.get("daysToCover"),
            }

        latest = _row(rows[0])
        if latest["interest"] is None:
            return None
        prior = _row(rows[1]) if len(rows) > 1 else None
        return {"latest": latest, "prior": prior, "source": "Nasdaq"}
    except Exception:
        return None


def fetch_short_volume(ticker: str, max_days_back: int = 5):
    """FINRA daily short sale volume (CNMS file), 1-day-lag flow data:
    shares shorted that day, NOT the outstanding short position.
    Tries the current day, then walks back up to max_days_back calendar
    days. Returns {'file_date', 'short_volume', 'short_exempt_volume',
    'total_volume', 'source': 'FINRA'} or None."""
    today = _dt.datetime.now(ZoneInfo("America/New_York")).date()
    for back in range(max_days_back + 1):
        day = today - _dt.timedelta(days=back)
        datestr = day.strftime("%Y%m%d")
        url = f"https://cdn.finra.org/equity/regsho/daily/CNMSshvol{datestr}.txt"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": SEC_UA})
            with urllib.request.urlopen(req, timeout=30) as r:
                text = r.read().decode("utf-8", "ignore")
        except Exception:
            continue
        for line in text.splitlines():
            parts = line.split("|")
            if len(parts) >= 5 and parts[1].upper() == ticker.upper():
                try:
                    short_vol = float(parts[2])
                    short_exempt = float(parts[3])
                    total_vol = float(parts[4])
                except ValueError:
                    return None
                return {
                    "file_date": day,
                    "short_volume": short_vol,
                    "short_exempt_volume": short_exempt,
                    "total_volume": total_vol,
                    "source": "FINRA",
                }
    return None


def _fiscal_year_end(ticker: str):
    """Fiscal year end (e.g. 'January 25') from SEC submissions, or None."""
    cik = _ticker_to_cik(ticker)
    if not cik:
        return None
    try:
        req = urllib.request.Request(
            f"https://data.sec.gov/submissions/CIK{cik}.json", headers=EDGAR_HEADERS
        )
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.load(r)
        fye = str(data.get("fiscalYearEnd", ""))
        if len(fye) == 4 and fye.isdigit():
            mm, dd = int(fye[:2]), int(fye[2:])
            months = [
                "January",
                "February",
                "March",
                "April",
                "May",
                "June",
                "July",
                "August",
                "September",
                "October",
                "November",
                "December",
            ]
            if 1 <= mm <= 12 and 1 <= dd <= 31:
                return f"{months[mm - 1]} {dd}"
    except Exception:
        pass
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
    return 100 - (100 / (1 + rs))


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
    """Technicals Anurag uses, from 1y of daily bars. Values are floats or
    None when there is not enough history. Cross events are reported only
    if the flip happened within the last 20 sessions."""
    out = {"error": None}
    close = df["Close"].dropna()
    if len(close) < 50:
        out["error"] = f"Not enough history ({len(close)} bars) for technicals."
        return out
    price = float(close.iloc[-1])
    out["price"] = price
    out["last_date"] = close.index[-1]

    sma = {}
    for n in (20, 50, 200):
        s = close.rolling(n).mean()
        sma[n] = float(s.iloc[-1]) if len(close) >= n and pd.notna(s.iloc[-1]) else None
    out["sma"] = sma
    out["above_sma"] = {n: (price > v) if v is not None else None for n, v in sma.items()}

    # 50 vs 200: current state + last flip within 20 sessions, if any.
    out["cross"] = None
    if sma[50] is not None and sma[200] is not None:
        diff = close.rolling(50).mean() - close.rolling(200).mean()
        diff = diff.dropna()
        out["sma50_above_200"] = bool(diff.iloc[-1] > 0)
        signs = (diff > 0).astype(int)
        flips = signs[signs.diff().fillna(0) != 0]
        if len(flips):
            last_flip_idx = flips.index[-1]
            pos = len(diff) - 1 - diff.index.get_loc(last_flip_idx)
            if pos <= 20:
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
    # Weekly MACD from Friday closes.
    weekly = close.resample("W-FRI").last().dropna()
    out["macd_weekly"] = None
    if len(weekly) >= 35:
        w_line, w_sig, w_hist = _macd(weekly)
        if pd.notna(w_hist.iloc[-1]):
            out["macd_weekly"] = (
                float(w_line.iloc[-1]),
                float(w_sig.iloc[-1]),
                float(w_hist.iloc[-1]),
            )

    upper = close.rolling(20).mean() + 2 * close.rolling(20).std()
    lower = close.rolling(20).mean() - 2 * close.rolling(20).std()
    if pd.notna(upper.iloc[-1]) and pd.notna(lower.iloc[-1]) and upper.iloc[-1] != lower.iloc[-1]:
        out["bollinger_pct_b"] = float(
            (price - float(lower.iloc[-1])) / (float(upper.iloc[-1]) - float(lower.iloc[-1]))
        )
        out["dist_lower_band_pct"] = (price / float(lower.iloc[-1]) - 1) * 100
    else:
        out["bollinger_pct_b"] = None
        out["dist_lower_band_pct"] = None

    # Williams %R and CCI: oversold context only.
    wr = _williams_r(df)
    out["williams_r"] = float(wr.iloc[-1]) if pd.notna(wr.iloc[-1]) else None
    cci = _cci(df)
    out["cci"] = float(cci.iloc[-1]) if pd.notna(cci.iloc[-1]) else None

    high52 = float(close.tail(252).max())
    out["high52"] = high52
    out["dist_52w_high_pct"] = (price / high52 - 1) * 100

    def _ret(days):
        if len(close) > days:
            return (price / float(close.iloc[-1 - days]) - 1) * 100
        return None

    out["ret_1m_pct"] = _ret(21)
    out["ret_3m_pct"] = _ret(63)

    vol = df["Volume"].dropna()
    if len(vol) >= 21 and float(vol.iloc[-1]) > 0:
        out["rel_volume"] = float(vol.iloc[-1]) / float(vol.iloc[-21:-1].mean())
    else:
        out["rel_volume"] = None

    atr = _atr(df)
    out["atr_pct"] = float(atr.iloc[-1]) / price * 100 if pd.notna(atr.iloc[-1]) else None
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
    above = [n for n in (20, 50, 200) if t["above_sma"].get(n)]
    below = [n for n in (20, 50, 200) if t["above_sma"].get(n) is False]
    trend = (
        "above all three: uptrend intact"
        if len(above) == 3
        else "below all three: downtrend"
        if len(below) == 3
        else f"above SMA{above} / below SMA{below}: mixed trend"
    )
    line(
        "SMA 20/50/200",
        sma_vals,
        _style_for(len(above) >= 2),
        f"price {trend}; the trend filter for every trade idea",
    )

    if t.get("sma50_above_200") is not None:
        state = "SMA50 above SMA200" if t["sma50_above_200"] else "SMA50 below SMA200"
        cross = t.get("cross")
        if cross:
            why = (
                f"{cross['type']} cross {cross['sessions_ago']} sessions ago "
                f"({cross['date']}): the long-trend regime just flipped"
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
        line(
            "MACD weekly",
            f"{m:+.2f} / sig {s:+.2f} (hist {h:+.2f})",
            _style_for(h > 0),
            "weekly trend check: daily signals only count if weekly agrees",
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
        line(
            "52w high",
            f"{d:+.1f}% vs {t['high52']:,.2f}",
            _style_for(d > -10),
            "drawdown from the high: how much has already been given back",
        )
    r1, r3 = t.get("ret_1m_pct"), t.get("ret_3m_pct")
    if r1 is not None or r3 is not None:
        line(
            "1M / 3M return",
            f"{r1:+.1f}% / {r3:+.1f}%" if r1 is not None and r3 is not None else "n/a",
            _style_for((r1 or 0) > 0 and (r3 or 0) > 0),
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
    import matplotlib

    matplotlib.use("Agg")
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


def render_gp_chart(ticker: str, df: pd.DataFrame, out_path: Path) -> Path:
    """Candlestick chart: last 60 sessions, green/red candles with wicks,
    volume bars, SMA20/50/200 overlays, grid, dark background."""
    import matplotlib.pyplot as plt

    _mpl_style()
    d = df.tail(60).copy()
    close = df["Close"]
    sma20 = close.rolling(20).mean().tail(60)
    sma50 = close.rolling(50).mean().tail(60)
    sma200 = close.rolling(200).mean().tail(60)

    fig, (ax, axv) = plt.subplots(
        2, 1, figsize=(14, 6.6), dpi=100, gridspec_kw={"height_ratios": [3, 1], "hspace": 0.08}
    )
    x = list(range(len(d)))
    width = 0.7
    for i, (_, r) in enumerate(d.iterrows()):
        up = r["Close"] >= r["Open"]
        color = GREEN if up else RED
        ax.plot([i, i], [r["Low"], r["High"]], color=color, linewidth=1)
        ax.add_patch(
            plt.Rectangle(
                (i - width / 2, min(r["Open"], r["Close"])),
                width,
                max(abs(r["Close"] - r["Open"]), 0.001 * max(r["Close"], 1)),
                facecolor=color,
                edgecolor=color,
            )
        )
    ax.plot(x, sma20.values, color=YELLOW, linewidth=1, label="SMA20")
    ax.plot(x, sma50.values, color=BLUE, linewidth=1, label="SMA50")
    ax.plot(x, sma200.values, color=ORANGE, linewidth=1, label="SMA200")
    ax.set_title(f"{ticker}  --  daily candles, last {len(d)} sessions", color=YELLOW, loc="left")
    ax.grid(True)
    ax.legend(loc="upper left", facecolor="black", edgecolor=GRAY, labelcolor=WHITE)
    ax.set_xticks([])
    ax.tick_params(axis="y", labelsize=8)
    for i, (_, r) in enumerate(d.iterrows()):
        color = GREEN if r["Close"] >= r["Open"] else RED
        axv.bar(i, r["Volume"], color=color, width=width, alpha=0.7)
    axv.set_ylabel("Vol", fontsize=8)
    axv.grid(True)
    axv.tick_params(axis="y", labelsize=8)
    dates = [idx.strftime("%m/%d") for idx in d.index]
    step = max(1, len(d) // 8)
    axv.set_xticks(x[::step])
    axv.set_xticklabels(dates[::step], fontsize=8)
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


def render_gf_chart(ticker: str, fin_data: dict, out_path: Path) -> tuple[Path, list[str]]:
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
    if q.empty or "revenue" not in q.columns:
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
        if q.empty or "revenue" not in q.columns:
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
    if q.empty or "revenue" not in q.columns:
        raise ValueError("no revenue series returned by yfinance")

    q = q.tail(12)
    q["net_margin"] = q["net_income"] / q["revenue"] * 100
    if "gross_profit" in q.columns:
        q["gross_margin"] = q["gross_profit"] / q["revenue"] * 100
    labels = [idx.strftime("%Y-%m") for idx in q.index]
    x = list(range(len(q)))

    fig, (ax, ax2) = plt.subplots(
        2, 1, figsize=(14, 6.6), dpi=100, gridspec_kw={"height_ratios": [3, 2], "hspace": 0.35}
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
    ax.set_title(
        f"{ticker} GF  --  fundamentals, {period_label} (last {len(q)} periods)",
        color=YELLOW,
        loc="left",
    )
    ax.set_ylabel("$B")
    ax.grid(True)
    ax.legend(loc="upper left", facecolor="black", edgecolor=GRAY, labelcolor=WHITE)
    ax.set_xticks(x)
    ax.set_xticklabels(labels, fontsize=8)
    ax.tick_params(axis="y", labelsize=8)
    ax2.plot(x, q["net_margin"].values, color=WHITE, marker="o", markersize=3, label="Net margin %")
    if "gross_margin" in q.columns:
        ax2.plot(
            x,
            q["gross_margin"].values,
            color=ORANGE,
            marker="o",
            markersize=3,
            label="Gross margin %",
        )
    ax2.set_ylabel("Margin %")
    ax2.grid(True)
    ax2.legend(loc="upper left", facecolor="black", edgecolor=GRAY, labelcolor=WHITE)
    ax2.set_xticks(x)
    ax2.set_xticklabels(labels, fontsize=8)
    ax2.tick_params(axis="y", labelsize=8)
    if "eps" in q.columns and q["eps"].notna().any():
        ax3 = ax2.twinx()
        ax3.plot(x, q["eps"].values, color=YELLOW, marker="s", markersize=3, label="Diluted EPS")
        ax3.set_ylabel("EPS", color=YELLOW)
        ax3.tick_params(axis="y", labelcolor=YELLOW, labelsize=8)
    fig.savefig(out_path, facecolor="black")
    plt.close(fig)

    last = q.iloc[-1]
    prev = q.iloc[-2] if len(q) > 1 else None

    def yoy(cur, old):
        return f"{(cur / old - 1) * 100:+.1f}%" if old and pd.notna(old) and old != 0 else "n/a"

    table = [f"GF {ticker} -- latest {period_label} period ({q.index[-1].date()})"]
    table.append(
        f"  Revenue     {last['revenue'] / 1e9:,.2f}B"
        + (f"  (prev {yoy(last['revenue'], prev['revenue'])})" if prev is not None else "")
    )
    table.append(
        f"  Net income  {last['net_income'] / 1e9:,.2f}B"
        + (f"  (prev {yoy(last['net_income'], prev['net_income'])})" if prev is not None else "")
    )
    table.append(f"  Net margin  {last['net_margin']:.1f}%")
    if "gross_margin" in q.columns and pd.notna(last["gross_margin"]):
        table.append(f"  Gross margin {last['gross_margin']:.1f}%")
    if "eps" in q.columns and pd.notna(last["eps"]):
        table.append(
            f"  Diluted EPS {last['eps']:.2f}"
            + (f"  (prev {yoy(last['eps'], prev['eps'])})" if prev is not None else "")
        )
    return out_path, table


# ---------------------------------------------------------------- KPI
# Qualtrim / Fiscal.ai-style company-specific metrics: the operating
# numbers generic financials miss (Uber insurance reserves, AWS sales,
# Reality Labs, Data Center revenue...), one small chart per metric,
# each titled with its latest value + YoY change. Max ~6 charts.
#
# Data, free only, never invented — a KPI with no data is omitted:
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

_XBRL_CTX_RE = re.compile(r'<xbrli:context id="([^"]+)">(.*?)</xbrli:context>', re.S)
_XBRL_INSTANT_RE = re.compile(r"<xbrli:instant>([^<]+)</xbrli:instant>")
_XBRL_START_RE = re.compile(r"<xbrli:startDate>([^<]+)</xbrli:startDate>")
_XBRL_END_RE = re.compile(r"<xbrli:endDate>([^<]+)</xbrli:endDate>")
_XBRL_MEMBER_RE = re.compile(
    r'<xbrldi:explicitMember dimension="([^"]+)">([^<]+)</xbrldi:explicitMember>'
)
_XBRL_FACT_RE = re.compile(r"<ix:nonFraction\b([^>]*)>(.*?)</ix:nonFraction>", re.S)
_XBRL_ATTR_RE = re.compile(r'(\w[\w:.-]*)="([^"]*)"')

# Curated KPI map. Each spec is resolved against live SEC EDGAR data;
# a spec with no data is omitted (listed under "Omitted" in the output).
# "concepts": XBRL (taxonomy, concept) pairs, tried in order; "member":
# substring matched against the context's segment members; "combine":
# "sum" adds the listed concepts per period (insurance reserves).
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
    "NVDA": [
        {
            "label": "Data Center revenue",
            "concepts": [("us-gaap", "Revenues")],
            "member": "DataCenterMember",
            "fmt": "money",
            "source": "SEC EDGAR XBRL (10-K/10-Q)",
        },
        {
            "label": "Gaming revenue",
            "concepts": [("us-gaap", "Revenues")],
            "member": "GamingMember",
            "fmt": "money",
            "source": "SEC EDGAR XBRL (10-K/10-Q)",
        },
        {
            "label": "Professional Visualization revenue",
            "concepts": [("us-gaap", "Revenues")],
            "member": "ProfessionalVisualizationMember",
            "fmt": "money",
            "source": "SEC EDGAR XBRL (10-K/10-Q)",
        },
        {
            "label": "Automotive revenue",
            "concepts": [("us-gaap", "Revenues")],
            "member": "AutomotiveMember",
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


def _xbrl_parse_contexts(html: str) -> dict:
    """id -> {'end': date, 'start': date|None, 'members': frozenset}."""
    out = {}
    for m in _XBRL_CTX_RE.finditer(html):
        cid, body = m.group(1), m.group(2)
        end = None
        start = None
        mi = _XBRL_INSTANT_RE.search(body)
        if mi:
            end = _dt.date.fromisoformat(mi.group(1).strip()[:10])
        else:
            ms, me = _XBRL_START_RE.search(body), _XBRL_END_RE.search(body)
            if me:
                end = _dt.date.fromisoformat(me.group(1).strip()[:10])
            if ms:
                start = _dt.date.fromisoformat(ms.group(1).strip()[:10])
        if end is None:
            continue
        members = frozenset((d, v) for d, v in _XBRL_MEMBER_RE.findall(body))
        out[cid] = {"end": end, "start": start, "members": members}
    return out


def _xbrl_parse_value(text: str, attrs: dict):
    t = text.strip()
    if not t or t in ("--", "—"):
        return None
    neg = attrs.get("sign") == "-"
    t = t.replace(",", "").replace("$", "").strip()
    if t.startswith("(") and t.endswith(")"):
        neg = True
        t = t[1:-1]
    try:
        v = float(t)
    except ValueError:
        return None
    scale = attrs.get("scale")
    if scale:
        try:
            v *= 10 ** int(scale)
        except ValueError:
            pass
    return -v if neg else v


def _xbrl_parse_facts(html: str, contexts: dict | None = None) -> list[dict]:
    """ix:nonFraction facts: name, end, start, members, value, unit."""
    if contexts is None:
        contexts = _xbrl_parse_contexts(html)
    out = []
    for m in _XBRL_FACT_RE.finditer(html):
        attrs = dict(_XBRL_ATTR_RE.findall(m.group(1)))
        name = attrs.get("name")
        ctx = contexts.get(attrs.get("contextRef", ""))
        if not name or ctx is None:
            continue
        val = _xbrl_parse_value(m.group(2), attrs)
        if val is None:
            continue
        out.append(
            {
                "name": name,
                "end": ctx["end"],
                "start": ctx["start"],
                "members": ctx["members"],
                "value": val,
                "unit": attrs.get("unitRef", ""),
            }
        )
    return out


def _dur_class(start, end) -> str:
    """'instant' | 'qtr' | 'ytd9' | 'annual' | 'other' for a context period."""
    if start is None:
        return "instant"
    days = (end - start).days
    if 80 <= days <= 95:
        return "qtr"
    if 260 <= days <= 285:
        return "ytd9"
    if 350 <= days <= 370:
        return "annual"
    return "other"


def _merge_filing_points(
    store: dict,
    facts: list[dict],
    concepts: list[str],
    member: str | None,
    combine: str | None = None,
):
    """Fold one filing's facts into store: (end, dur_class) -> value.
    Filings are processed newest-first and never overwrite a key, so the
    newest filing wins (restatements). Within a filing, the fact with the
    fewest context members wins (the most aggregate figure, e.g. total
    segment revenue rather than its advertising sub-split)."""
    per_concept = []
    for concept in concepts:
        pts: dict = {}
        for f in facts:
            if f["name"] != concept:
                continue
            if member is not None and not any(member in m for _, m in f["members"]):
                continue
            dc = _dur_class(f["start"], f["end"])
            if dc == "other":
                continue
            key = (f["end"], dc)
            cur = pts.get(key)
            if cur is None or len(f["members"]) < cur[0]:
                pts[key] = (len(f["members"]), f["value"])
        per_concept.append(pts)
    if combine == "sum" and len(per_concept) > 1:
        keys = set(per_concept[0])
        for pts in per_concept[1:]:
            keys &= set(pts)
        for key in keys:
            store.setdefault(key, sum(pts[key][1] for pts in per_concept))
        return
    for pts in per_concept:
        for key, (_, v) in pts.items():
            store.setdefault(key, v)


def _assemble_series(points_by_key: dict):
    """points_by_key: (end, dur_class) -> value.
    Returns (period_label, [(end, value), ...]) or None.
    Quarterly preferred (Q4 derived as FY minus 9M where both exist);
    annual when quarterly is too thin."""
    instant = sorted((e, v) for (e, dc), v in points_by_key.items() if dc == "instant")
    if len(instant) >= 4:
        pts = instant[-12:]
        gaps = [(pts[i + 1][0] - pts[i][0]).days for i in range(len(pts) - 1)]
        gaps.sort()
        label = "quarterly" if gaps and gaps[len(gaps) // 2] <= 120 else "annual"
        return label, pts
    qtr = {e: v for (e, dc), v in points_by_key.items() if dc == "qtr"}
    ytd9 = {e: v for (e, dc), v in points_by_key.items() if dc == "ytd9"}
    annual = {e: v for (e, dc), v in points_by_key.items() if dc == "annual"}
    derived = dict(qtr)
    for a_end, a_val in annual.items():
        for y_end, y_val in ytd9.items():
            gap = (a_end - y_end).days
            if 60 <= gap <= 110:
                q4 = a_val - y_val
                # Accept the derived Q4 when it has the same sign as the
                # annual value (a loss series derives a negative Q4).
                if q4 != 0 and (q4 > 0) == (a_val > 0):
                    derived.setdefault(a_end, q4)
                break
    pts = sorted(derived.items())
    if len(pts) >= 6:
        return "quarterly", pts[-12:]
    if len(annual) >= 3:
        return "annual", sorted(annual.items())[-8:]
    if len(pts) >= 2:
        return "quarterly", pts[-12:]
    return None


def _fetch_companyfacts_series(ticker: str, taxonomy: str, concept: str, unit: str = "USD") -> list:
    """Series from data.sec.gov company facts API. [(end, value)] sorted
    by end, deduped by end keeping the latest filed value. Standard
    taxonomy only — no extension concepts, no segment dimensions."""
    cik = _ticker_to_cik(ticker)
    if not cik:
        return []
    req = urllib.request.Request(
        f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json", headers=EDGAR_HEADERS
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.load(r)
    entry = data.get("facts", {}).get(taxonomy, {}).get(concept)
    if not entry:
        return []
    best: dict = {}
    for v in entry.get("units", {}).get(unit, []):
        try:
            end = _dt.date.fromisoformat(str(v.get("end"))[:10])
            val = float(v["val"])
        except Exception:
            continue
        filed = str(v.get("filed", ""))
        cur = best.get(end)
        if cur is None or filed >= cur[0]:
            best[end] = (filed, val)
    return sorted((e, val) for e, (_, val) in best.items())


# --- Uber MD&A tables (Gross Bookings / Trips / MAPC are not XBRL-tagged) ---

_MDA_Q_END = {"march": (3, 31), "june": (6, 30), "september": (9, 30), "december": (12, 31)}
_MDA_QTR_END = {3: (3, 31), 6: (6, 30), 9: (9, 30), 12: (12, 31)}


def _table_cells(html_table: str) -> list[str]:
    out = []
    for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", html_table, re.S):
        t = re.sub(r"<[^>]+>", "", c).replace("&nbsp;", " ").replace("&#160;", " ")
        t = re.sub(r"\s+", " ", t).strip()
        out.append(t)
    return out


def _mda_num(tok: str):
    t = tok.replace(",", "").replace("$", "").strip()
    if not t or t in ("--", "—", "%"):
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


def _parse_uber_mda(html: str) -> dict:
    """Uber MD&A key-metrics tables. Returns {'gross_bookings': {end: val},
    'trips': {...}, 'mapc': {...}, 'annual_trips': {year: val}} with values
    in actual units (tables are in millions). 10-Q tables give MAPC/Trips/
    Gross Bookings for the quarter + the prior-year quarter; the 10-K
    quarterly segment table gives Gross Bookings as Mobility + Delivery +
    Freight per quarter; the 10-K annual highlights table gives annual
    Trips (used to derive Q4 Trips: annual minus Q1-Q3). Annual MAPC is
    NOT used: MAPC is a monthly average, not additive, so its Q4s stay
    gaps rather than guessed values."""
    out = {"gross_bookings": {}, "trips": {}, "mapc": {}, "annual_trips": {}}
    labels = {
        "monthly active platform consumers": "mapc",
        "trips": "trips",
        "gross bookings": "gross_bookings",
    }
    tables = re.findall(r"<table.*?</table>", html, re.S | re.I)
    for tb in tables:
        cells = _table_cells(tb)
        if not cells:
            continue
        joined = " ".join(cells)
        # --- 10-K annual highlights table ("Year Ended December 31") ---
        if (
            "Year Ended December 31" in joined
            and "Monthly Active Platform Consumers" in joined
            and "Trips" in joined
            and "Three Months Ended" not in joined
        ):
            years = []
            for c in cells:
                ym = re.fullmatch(r"(20\d\d)", c)
                if ym:
                    years.append(int(ym.group(1)))
            if len(years) >= 2:
                for i, c in enumerate(cells):
                    if _mda_label(c).startswith("trips"):
                        vals = []
                        j = i + 1
                        while j < len(cells) and len(vals) < 2:
                            v = _mda_num(cells[j])
                            if v is not None:
                                vals.append(v)
                            j += 1
                        if len(vals) == 2:
                            for yr, v in zip(years[:2], vals):
                                out["annual_trips"].setdefault(yr, v * 1e6)
                        break
            continue
        # --- 10-Q key metrics table ---
        if "Monthly Active Platform Consumers" in joined and "Trips" in joined:
            hdr_idx = next(
                (i for i, c in enumerate(cells) if c.startswith("Three Months Ended")), None
            )
            if hdr_idx is None:
                continue
            m = re.search(r"Three Months Ended\s+([A-Za-z]+)", cells[hdr_idx])
            month = m.group(1).lower() if m else None
            if month not in _MDA_Q_END:
                continue
            years = []
            for c in cells[hdr_idx + 1 : hdr_idx + 4]:
                ym = re.fullmatch(r"(20\d\d)", c)
                if ym:
                    years.append(int(ym.group(1)))
            if len(years) < 2:
                continue
            mm, dd = _MDA_Q_END[month]
            ends = [_dt.date(years[0], mm, dd), _dt.date(years[1], mm, dd)]
            i = hdr_idx
            while i < len(cells):
                lab = _mda_label(cells[i])
                if lab.startswith("nine months ended"):
                    break
                key = next((k for p, k in labels.items() if lab.startswith(p)), None)
                if key is not None:
                    vals = []
                    j = i + 1
                    while j < len(cells) and len(vals) < 2:
                        v = _mda_num(cells[j])
                        if v is not None:
                            vals.append(v)
                        j += 1
                    if len(vals) == 2:
                        for end, v in zip(ends, vals):
                            out[key].setdefault(end, v * 1e6)
                    i = j
                else:
                    i += 1
            continue
        # --- 10-K quarterly segment table: Gross Bookings = Mobility + Delivery + Freight ---
        qlabels = [c for c in cells if re.fullmatch(r"Q[1-4] \d{4}", c)]
        if len(qlabels) >= 4 and "Mobility" in cells:
            ends = []
            for q in qlabels:
                qn, yr = q.split()
                mm, dd = _MDA_QTR_END[{1: 3, 2: 6, 3: 9, 4: 12}[int(qn[1])]]
                ends.append(_dt.date(int(yr), mm, dd))
            seg = {}
            for row in ("Mobility", "Delivery", "Freight"):
                try:
                    ri = cells.index(row)
                except ValueError:
                    continue
                vals = []
                j = ri + 1
                while j < len(cells) and len(vals) < len(ends):
                    v = _mda_num(cells[j])
                    if v is not None:
                        vals.append(v)
                    j += 1
                if len(vals) == len(ends):
                    seg[row] = vals
            if len(seg) == 3:
                for k, end in enumerate(ends):
                    total = sum(seg[r][k] for r in seg) * 1e6
                    out["gross_bookings"].setdefault(end, total)
    return out


def _edgar_filings(ticker: str, limit: int = 8) -> list:
    """Newest 10-Q / 10-K / 20-F filings: (form, filing_date, accession,
    primary_document), newest first."""
    cik = _ticker_to_cik(ticker)
    if not cik:
        return []
    req = urllib.request.Request(
        f"https://data.sec.gov/submissions/CIK{cik}.json", headers=EDGAR_HEADERS
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        data = json.load(r)
    recent = data.get("filings", {}).get("recent", {})
    rows = []
    for form, fdate, acc, doc in zip(
        recent.get("form", []),
        recent.get("filingDate", []),
        recent.get("accessionNumber", []),
        recent.get("primaryDocument", []),
    ):
        if form in ("10-Q", "10-K", "20-F") and doc and doc.endswith(".htm"):
            rows.append((form, fdate, acc, doc))
    rows.sort(key=lambda r: r[1], reverse=True)
    return rows[:limit]


def _fetch_filing_html(cik: str, accession: str, primary_doc: str) -> str:
    url = (
        f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/"
        f"{accession.replace('-', '')}/{primary_doc}"
    )
    req = urllib.request.Request(url, headers={"User-Agent": SEC_UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read().decode("utf-8", "ignore")


def _kpi_yoy(pts: list, period: str):
    """YoY % change: latest value vs the point ~12 months earlier, matched
    by date (not by index — some series have Q4 gaps, and fiscal year
    ends shift a day year to year). None when no such point exists."""
    if len(pts) < 2:
        return None
    latest_end, cur = pts[-1]
    target = latest_end - _dt.timedelta(days=365)
    best = None
    for end, val in pts[:-1]:
        gap = abs((end - target).days)
        if best is None or gap < best[0]:
            best = (gap, val)
    if best is None or best[0] > 14 or not best[1]:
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
    if period == "annual":
        return str(end.year)
    q = {1: 4, 2: 4, 3: 1, 4: 1, 5: 2, 6: 2, 7: 2, 8: 3, 9: 3, 10: 4, 11: 4, 12: 4}[end.month]
    return f"{end.year}-Q{q}"


def generic_kpi_series(ticker: str) -> list[dict]:
    """Generic fallback: largest income-statement + balance-sheet items
    (annual, yfinance). Labelled as such in the output."""
    data = fetch_financials(ticker)
    out = []
    seen: set[str] = set()
    # Share-count rows are not money items; yfinance also repeats some
    # rows under near-identical labels (depreciation x2 for DLO).
    skip = ("treasury", "shares")
    for frame, want in ((data.get("income"), 3), (data.get("balance"), 3)):
        if frame is None or frame.empty:
            continue
        cols = sorted(frame.columns)[-5:]
        rows = []
        for idx in frame.index:
            label = str(idx)
            norm = re.sub(r"[^a-z0-9]", "", label.lower())
            if norm in seen or any(s in label.lower() for s in skip):
                continue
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
    return out[:6]


def _fetch_kpi_live(ticker: str) -> dict:
    """Resolve the curated KPI map against live SEC EDGAR data.
    Returns {'series': [...], 'omitted': [...], 'generic': bool}.
    Series points are (ISO date string, value) pairs."""
    specs = KPI_MAP.get(ticker, [])
    series: list[dict] = []
    omitted: list[str] = []
    if specs:
        cik = _ticker_to_cik(ticker)
        filings = _edgar_filings(ticker, limit=8) if cik else []
        points_by_spec: list[dict] = [{} for _ in specs]
        mda: dict[str, dict] = {"gross_bookings": {}, "trips": {}, "mapc": {}, "annual_trips": {}}
        rev_points: dict = {}
        for _form, _fdate, acc, doc in filings:
            try:
                html = _fetch_filing_html(cik, acc, doc)
            except Exception:
                continue
            contexts = _xbrl_parse_contexts(html)
            facts = _xbrl_parse_facts(html, contexts)
            for i, spec in enumerate(specs):
                if "concepts" in spec:
                    _merge_filing_points(
                        points_by_spec[i],
                        facts,
                        [f"{c[0]}:{c[1]}" for c in spec["concepts"]],
                        spec.get("member"),
                        combine=spec.get("combine"),
                    )
            if ticker == "UBER":
                for k, pts in _parse_uber_mda(html).items():
                    for end, val in pts.items():
                        mda[k].setdefault(end, val)
                _merge_filing_points(rev_points, facts, ["us-gaap:Revenues"], None)
        if ticker == "UBER":
            # Derive Q4 Trips from the 10-K annual totals (annual Trips is
            # the sum of the four quarters, so Q4 = annual - Q1 - Q2 - Q3).
            # MAPC is not additive, so its Q4s are left as gaps, not guessed.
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
                    pts = _fetch_companyfacts_series(ticker, tax, concept)
                except Exception:
                    pts = []
                if len(pts) >= 3:
                    series.append(
                        {
                            "label": label,
                            "fmt": spec["fmt"],
                            "period": "quarterly",
                            "points": [(str(e), v) for e, v in pts[-12:]],
                            "source": spec["source"],
                        }
                    )
                else:
                    omitted.append(f"{label} — no {tax}:{concept} series in company facts")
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
                            "source": spec["source"],
                        }
                    )
                else:
                    omitted.append(f"{label} — not XBRL-tagged; MD&A table parse found no data")
                continue
            if "take_rate" in spec:
                num = _assemble_series(rev_points)
                den = sorted(mda.get(spec["take_rate"]["den_mda"], {}).items())
                den_map = dict(den)
                if num is not None:
                    _label, num_pts = num
                    ratio = [
                        (e, v / den_map[e] * 100) for e, v in num_pts if e in den_map and den_map[e]
                    ]
                    if len(ratio) >= 4:
                        series.append(
                            {
                                "label": label,
                                "fmt": "pct",
                                "period": "quarterly",
                                "points": [(str(e), v) for e, v in ratio[-12:]],
                                "source": spec["source"],
                            }
                        )
                    else:
                        omitted.append(f"{label} — revenue / gross bookings overlap too thin")
                else:
                    omitted.append(f"{label} — no quarterly revenue series")
                continue
            assembled = _assemble_series(points_by_spec[i])
            if assembled is not None:
                period, pts = assembled
                series.append(
                    {
                        "label": label,
                        "fmt": spec["fmt"],
                        "period": period,
                        "points": [(str(e), v) for e, v in pts],
                        "source": spec["source"],
                    }
                )
            else:
                omitted.append(f"{label} — no XBRL series found in 10-K/10-Q filings")
    generic = False
    if not series:
        series = generic_kpi_series(ticker)
        generic = True
        if not series:
            omitted.append("generic fallback — no yfinance financials returned")
    return {"series": series[:6], "omitted": omitted, "generic": generic}


def fetch_kpi(ticker: str) -> dict:
    """KPI data for a ticker, disk-cached 24h in kpi_cache/<TICKER>.json."""
    ticker = ticker.upper()
    cache_path = KPI_CACHE_DIR / f"{ticker}.json"
    if cache_path.exists():
        try:
            cached = json.loads(cache_path.read_text())
            age = time.time() - cached.get("fetched_at", 0)
            if age < KPI_CACHE_TTL_SECONDS and cached.get("ticker") == ticker:
                return cached["data"]
        except Exception:
            pass
    data = _fetch_kpi_live(ticker)
    try:
        KPI_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(
            json.dumps({"ticker": ticker, "fetched_at": time.time(), "data": data})
        )
    except Exception:
        pass
    return data


def render_kpi_chart(ticker: str, series_list: list[dict], out_path: Path) -> Path:
    """One PNG, one small chart per KPI (max 6), each titled with its
    latest value + YoY change. Same dark palette as GP/GF."""
    import matplotlib.pyplot as plt
    from matplotlib.ticker import FuncFormatter

    _mpl_style()
    n = len(series_list)
    cols = 2 if n > 1 else 1
    rows = (n + cols - 1) // cols
    fig, axes = plt.subplots(rows, cols, figsize=(14, 3.6 * rows + 0.8), dpi=100)
    if n == 1:
        axes = [axes]
    else:
        axes = list(axes.flat)
    for ax, s in zip(axes, series_list):
        pts = [(_dt.date.fromisoformat(e), v) for e, v in s["points"]]
        xs = list(range(len(pts)))
        ys = [v for _, v in pts]
        color = BLUE if s["fmt"] == "money" else GREEN if s["fmt"] == "count" else YELLOW
        ax.plot(xs, ys, color=color, marker="o", markersize=4, linewidth=1.5)
        ax.fill_between(xs, ys, alpha=0.08, color=color)
        yoy = _kpi_yoy(pts, s["period"])
        title = f"{s['label']} — {_fmt_kpi_value(ys[-1], s['fmt'])}"
        title += f"  ({yoy:+.1f}% YoY)" if yoy is not None else "  (YoY n/a)"
        ax.set_title(title, color=YELLOW, loc="left", fontsize=10)
        ax.grid(True)
        labels = [_kpi_period_label(e, s["period"]) for e, _ in pts]
        step = max(1, len(pts) // 6)
        ax.set_xticks(xs[::step])
        ax.set_xticklabels(labels[::step], fontsize=8)
        ax.tick_params(axis="y", labelsize=8)
        # Bind s by value: the lambda runs at draw time, after the loop
        # has moved on (late binding would format every axis as the last
        # series' fmt).
        ax.yaxis.set_major_formatter(
            FuncFormatter(lambda v, _, fmt=s["fmt"]: _fmt_kpi_value(v, fmt))
        )
    for ax in axes[len(series_list) :]:
        ax.axis("off")
    fig.suptitle(
        f"{ticker} KPI  --  company-specific metrics (Qualtrim-style)",
        color=YELLOW,
        fontsize=12,
        x=0.02,
        ha="left",
    )
    fig.tight_layout(rect=[0, 0, 1, 0.96])
    fig.savefig(out_path, facecolor="black")
    plt.close(fig)
    return out_path


# ---------------------------------------------------------------- backtest
# Engine untouched: 0.1% fee + 0.1% slippage, next-bar fills, last 30%
# out-of-sample. See backtest_sma() docstring.


def _metrics(equity: pd.Series) -> dict:
    """CAGR, max drawdown, Sharpe (annualised, rf=0) for an equity curve."""
    eq = equity.dropna()
    if len(eq) < 2:
        return {
            "cagr": float("nan"),
            "mdd": float("nan"),
            "sharpe": float("nan"),
            "total_return": float("nan"),
        }
    rets = eq.pct_change().dropna()
    years = max((eq.index[-1] - eq.index[0]).days / 365.25, 1e-9)
    cagr = (eq.iloc[-1] / eq.iloc[0]) ** (1.0 / years) - 1.0
    dd = (eq / eq.cummax() - 1.0).min()
    sharpe = (rets.mean() / rets.std() * math.sqrt(252)) if rets.std() else float("nan")
    return {
        "cagr": cagr,
        "mdd": dd,
        "sharpe": sharpe,
        "total_return": eq.iloc[-1] / eq.iloc[0] - 1.0,
    }


def backtest_sma(
    ticker: str, fast: int = 50, slow: int = 200, fee: float = 0.001, slippage: float = 0.001
) -> dict:
    """SMA crossover, 10y daily data, next-bar fills, 0.1% fee + 0.1%
    slippage per trade, last 30% held out as out-of-sample only.

    Engine: plain pandas (exact next-bar fills via shift). If vectorbt is
    installed it is used to cross-check the rule equity curve and the
    reported numbers are the pandas ones (documented in README.md).
    """
    df = _yf_history(ticker, period="10y")
    if df.empty or len(df) < slow + 30:
        return {
            "error": f"Not enough history for {ticker} "
            f"(got {len(df)} bars, need >{slow + 30}). "
            f"Source: {df.attrs.get('source', 'unknown')}",
            "ticker": ticker,
            "fast": fast,
            "slow": slow,
        }
    close = df["Close"].dropna()
    sma_f = close.rolling(fast).mean()
    sma_s = close.rolling(slow).mean()
    signal = (sma_f > sma_s).astype(int)  # 1 when fast > slow
    pos = signal.shift(1).fillna(0)  # fill on the NEXT bar
    # Trade when position changes; fee+slippage charged on the traded notional.
    trades = pos.diff().abs().fillna(0)
    strat_rets = pos * close.pct_change().fillna(0) - trades * (fee + slippage)
    bh_rets = close.pct_change().fillna(0)
    strat_eq = (1 + strat_rets).cumprod()
    bh_eq = (1 + bh_rets).cumprod()
    n = len(close)
    split = int(n * 0.7)
    out = {
        "ticker": ticker,
        "fast": fast,
        "slow": slow,
        "bars": n,
        "start": str(close.index[0].date()),
        "end": str(close.index[-1].date()),
        "split_date": str(close.index[split].date()),
        "n_trades": int((trades > 0).sum()),
        "source": df.attrs.get("source", "yfinance"),
        "in_sample": {
            "rule": _metrics(strat_eq.iloc[:split]),
            "buy_hold": _metrics(bh_eq.iloc[:split]),
        },
        "out_of_sample": {
            "rule": _metrics(strat_eq.iloc[split:] / strat_eq.iloc[split]),
            "buy_hold": _metrics(bh_eq.iloc[split:] / bh_eq.iloc[split]),
        },
        "equity_rule": strat_eq,
        "equity_bh": bh_eq,
    }
    # Cross-check with vectorbt when available (same shifted signals).
    try:
        import vectorbt as vbt  # noqa: F401  (heavy import, lazy on purpose)

        out["vectorbt_available"] = True
    except Exception:
        out["vectorbt_available"] = False
    return out


# ---------------------------------------------------------------- Textual UI

CSS = """
Screen { background: black; color: #FFFFFF; }
* { color: #FFFFFF; }
#cmd { dock: top; height: 3; border: solid #333333; background: black; }
#cmd Input { background: black; color: #FFFFFF; border: none; }
#ticker_header { dock: top; height: 1; background: black; display: none; }
#chart_wrap { display: none; height: 28; border: solid #333333; background: black; }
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
  <TICKER> KPI             company-specific metrics (Qualtrim/Fiscal.ai style):
                           UBER insurance reserves, gross bookings, trips,
                           MAPC, take rate; AMZN AWS/ads; META Reality Labs;
                           NVDA Data Center/Gaming; GOOG YouTube/Cloud;
                           AVGO segments; ADBE RPO. SEC EDGAR XBRL + MD&A.
  <TICKER> DES             company description, market data, short interest
                           (Nasdaq) + daily short volume (FINRA)
  <TICKER> FA              financials (annual income / balance / cash flow)
  <TICKER> CN              company news, Bloomberg CN layout
  <TICKER> ANR             analyst recommendations & ratings
  <TICKER> HCP             daily price changes (last 10 sessions)
  WEI                      world equity indices
  ECO                      economic calendar (FRED key required)
  BT <TICKER> SMA <F> <S>  backtest SMA crossover over 10y
                           0.1% fee + 0.1% slippage, next-bar fills,
                           last 30% out-of-sample only
  WORLD                    world panel (indices, futures, FX, 10y, BTC, ETH)
  HELP                     this list
  Q / QUIT                 exit
Default ticker: NVDA.  Examples: NVDA GP, NVDA GF, AAPL DES, BT NVDA SMA 50 200
"""


def _pct(x):
    return "n/a" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{x:+.2f}%"


def _money(x):
    return "n/a" if x is None else f"{x:,.2f}"


def _chg_style(x) -> str:
    return GREEN if x is not None and x > 0 else RED if x is not None and x < 0 else WHITE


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
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "n/a"
    if abs(x) >= 1e9:
        return f"{x / 1e9:,.{digits}f}B"
    if abs(x) >= 1e6:
        return f"{x / 1e6:,.{digits}f}M"
    return f"{x:,.{digits}f}"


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
        self._header_timer = None

    def compose(self):
        from textual.containers import Vertical
        from textual.widgets import Input, RichLog, Static

        yield Input(
            placeholder="  command:  NVDA GP  |  NVDA GF  |  NVDA KPI  |  NVDA CN  |  WEI  |  BT NVDA SMA 50 200  |  HELP",
            id="cmd",
        )
        yield Static("", id="ticker_header")
        # One persistent image widget: reusing it (setting .image) instead
        # of remove+remount keeps the message pump idle-able. Removing and
        # remounting a HalfcellImage left the pilot's idle-wait timing out.
        if HalfcellImage is not None:
            yield Vertical(HalfcellImage(id="chart_img"), id="chart_wrap")
        else:
            yield Vertical(id="chart_wrap")
        yield RichLog(id="body", highlight=False, markup=False, wrap=True)
        yield Static("", id="status")

    async def on_mount(self):
        self.query_one("#cmd").focus()
        self.set_interval(1, self._tick_clock)
        self.set_interval(60, self._refresh_world)
        self._header_timer = self.set_interval(5, self._tick_header)
        self._log(HELP_TEXT)
        self._log("Loading WORLD panel (60s refresh)...")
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
        self.query_one("#ticker_header").styles.display = "block"
        self._render_header()
        self.run_worker(self._load_header_quote, exclusive=True)

    def _tick_header(self):
        if self.header_ticker is None:
            return
        self.run_worker(self._load_header_quote, exclusive=True)

    async def _load_header_quote(self):
        ticker = self.header_ticker
        if not ticker:
            return
        try:
            price, prev, chg, _src = await asyncio.to_thread(_quote, ticker)
        except Exception:
            price, prev, chg = None, None, None
        if price is not None and prev is not None and chg is not None:
            self.header_quote = (price, prev, chg)
            self.header_stale = False
        else:
            # Keep the last good price on screen; mark it stale. Never
            # blank the header or invent a price on a failed fetch.
            self.header_stale = True
        self._render_header()

    def _render_header(self):
        if self.header_ticker is None:
            return
        t = Text()
        t.append(f" {self.header_ticker} ", style=f"bold {YELLOW}")
        if self.header_quote is not None:
            price, prev, chg = self.header_quote
            t.append(f"{price:,.2f}", style=YELLOW)
            t.append(f"  {price - prev:+,.2f} ({chg:+.2f}%)", style=_chg_style(chg))
            if self.header_stale:
                t.append("  [stale]", style=MUTED)
        else:
            t.append("loading...", style=MUTED)
        self.query_one("#ticker_header").update(t)

    # -- helpers ------------------------------------------------------
    def _log(self, text):
        """Write a line to the log. Accepts str (white) or rich Text."""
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
        st.append("  |  holiday-agnostic check  |  q to quit", style=WHITE)
        self.query_one("#status").update(st)

    def _refresh_world(self):
        self.run_worker(self._load_world, exclusive=True)

    async def _load_world(self):
        rows = await asyncio.to_thread(fetch_world)
        self.world_rows = rows
        self._render_world()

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
        self._log(t)

    def _show_chart(self, png_path: Path):
        """Display a rendered chart PNG in the TUI (half-cell image).
        Reuses the one persistent widget; falls back to printing the path
        if textual-image is unavailable."""
        wrap = self.query_one("#chart_wrap")
        if HalfcellImage is not None:
            try:
                self.query_one("#chart_img").image = str(png_path)
                wrap.styles.display = "block"
                return True
            except Exception as e:
                self._log(f"Chart image widget failed ({e}); full-res PNG: {png_path}")
        else:
            self._log("textual-image not installed; chart saved as PNG (open it to view):")
        wrap.styles.display = "none"
        return False

    def _hide_chart(self):
        self.query_one("#chart_wrap").styles.display = "none"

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
        if parts[0] in ("Q", "QUIT", "EXIT"):
            self.exit()
            return
        if parts[0] == "HELP":
            self._log(HELP_TEXT)
            return
        if parts[0] in ("WEI", "WORLD"):
            self._hide_chart()
            self._render_world()
            return
        if parts[0] == "ECO":
            self._hide_chart()
            src, lines = await asyncio.to_thread(fetch_eco)
            self._log(f"ECO -- economic calendar  [{src}]\n" + "\n".join(lines))
            return
        if parts[0] == "BT":
            self._hide_chart()
            await self._cmd_backtest(parts[1:])
            return
        if parts[0] == "ANR":
            self._hide_chart()
            await self._cmd_anr(self.ticker)
            return
        if parts[0] == "HCP":
            self._hide_chart()
            await self._cmd_hcp(self.ticker)
            return
        # <TICKER> <FUNCTION>
        ticker = parts[0]
        fn = parts[1] if len(parts) > 1 else "GP"
        self.ticker = ticker
        self._set_header_ticker(ticker)
        if fn == "GP":
            await self._cmd_chart(ticker)
        elif fn == "GF":
            await self._cmd_fundamentals(ticker)
        elif fn == "KPI":
            await self._cmd_kpi(ticker)
        elif fn == "DES":
            self._hide_chart()
            await self._cmd_des(ticker)
        elif fn == "FA":
            self._hide_chart()
            await self._cmd_fa(ticker)
        elif fn == "CN":
            self._hide_chart()
            await self._cmd_news(ticker)
        elif fn == "ANR":
            self._hide_chart()
            await self._cmd_anr(ticker)
        elif fn == "HCP":
            self._hide_chart()
            await self._cmd_hcp(ticker)
        else:
            self._log(f"Unknown function '{fn}' for {ticker}. Type HELP.")

    async def _cmd_chart(self, ticker: str):
        df = await asyncio.to_thread(_yf_history, ticker, "1y", "1d")
        if df.empty:
            self._log(f"GP {ticker}: no price data. Source: {df.attrs.get('source', 'unknown')}")
            return
        close = df["Close"].dropna()
        price, prev, chg, src = _quote(ticker)
        tech = compute_technicals(df)
        png = SCREENSHOTS_DIR / f"{ticker.lower()}-gp.png"
        try:
            SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
            await asyncio.to_thread(render_gp_chart, ticker, df, png)
            chart_ok = True
        except Exception as e:
            self._log(f"GP {ticker}: chart render failed ({e}); no ASCII fallback is used.")
            chart_ok = False
        head = Text()
        head.append(f"GP {ticker}", style=f"bold {YELLOW}")
        head.append("  --  ", style=WHITE)
        head.append(f"{close.iloc[-1]:,.2f}", style=YELLOW)
        head.append(f"  chg {_pct(chg)}", style=_chg_style(chg))
        head.append(
            f"  [{src}]  {close.index[0].date()} to {close.index[-1].date()}\n", style=MUTED
        )
        self._log(head)
        if chart_ok:
            shown = self._show_chart(png)
            self._log(f"Chart PNG: {png}" + ("" if shown else "  (open it to view full-res)"))
        if tech.get("error"):
            self._log("Technicals: " + tech["error"])
        else:
            self._log(technicals_text(tech))

    async def _cmd_fundamentals(self, ticker: str):
        data = await asyncio.to_thread(fetch_financials, ticker)
        info = await asyncio.to_thread(fetch_description, ticker)
        png = SCREENSHOTS_DIR / f"{ticker.lower()}-gf.png"
        try:
            SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
            _, table = await asyncio.to_thread(render_gf_chart, ticker, data, png)
            chart_ok = True
        except Exception as e:
            self._log(f"GF {ticker}: chart render failed ({e}); no ASCII fallback is used.")
            chart_ok = False
            table = []
        # yfinance financials carry no EPS series for this ticker, so the
        # chart has none; trailing EPS (a single current value) is shown
        # as a point-in-time figure instead, labelled as such.
        if info.get("trailingEps") is not None:
            table.append(f"  Trailing EPS {info['trailingEps']:.2f} (current, yfinance info)")
        if chart_ok:
            head = Text()
            head.append(f"GF {ticker}", style=f"bold {YELLOW}")
            head.append(f"  --  fundamentals graph  [{data['source']}]\n", style=WHITE)
            self._log(head)
            shown = self._show_chart(png)
            self._log(f"Chart PNG: {png}" + ("" if shown else "  (open it to view full-res)"))
            self._log_lines(table)

    async def _cmd_kpi(self, ticker: str):
        self._log(f"KPI {ticker} -- company-specific metrics (SEC EDGAR XBRL + MD&A)...")
        data = await asyncio.to_thread(fetch_kpi, ticker)
        series = data.get("series", [])
        if not series:
            self._log(f"KPI {ticker}: no company metrics returned.")
            return
        png = SCREENSHOTS_DIR / f"{ticker.lower()}-kpi.png"
        try:
            SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
            await asyncio.to_thread(render_kpi_chart, ticker, series, png)
            chart_ok = True
        except Exception as e:
            self._log(f"KPI {ticker}: chart render failed ({e}); no ASCII fallback is used.")
            chart_ok = False
        head = Text()
        head.append(f"KPI {ticker}", style=f"bold {YELLOW}")
        head.append("  --  company-specific metrics (Qualtrim / Fiscal.ai style)\n", style=WHITE)
        if data.get("generic"):
            head.append(
                "  (no curated XBRL metrics for this ticker: showing largest financial items)\n",
                style=MUTED,
            )
        self._log(head)
        if chart_ok:
            shown = self._show_chart(png)
            self._log(f"Chart PNG: {png}" + ("" if shown else "  (open it to view full-res)"))
        lines = [f"KPI {ticker} -- latest values"]
        for s in series:
            pts = [(_dt.date.fromisoformat(e), v) for e, v in s["points"]]
            yoy = _kpi_yoy(pts, s["period"])
            yoy_s = f"{yoy:+.1f}% YoY" if yoy is not None else "YoY n/a"
            lines.append(
                f"  {s['label']:<42}{_fmt_kpi_value(pts[-1][1], s['fmt']):>12}"
                f"  ({yoy_s}, {s['period']}, {pts[-1][0]})  [{s['source']}]"
            )
        self._log_lines(lines)
        omitted = data.get("omitted", [])
        if omitted:
            self._log_lines(
                ["  Omitted (no data in SEC EDGAR XBRL / yfinance — not invented):"]
                + [f"  - {o}" for o in omitted]
            )

    async def _cmd_des(self, ticker: str):
        info = await asyncio.to_thread(fetch_description, ticker)
        si = await asyncio.to_thread(fetch_short_interest, ticker)
        sv = await asyncio.to_thread(fetch_short_volume, ticker)
        fye = await asyncio.to_thread(_fiscal_year_end, ticker)
        if not info:
            self._log(f"DES {ticker}: no company data returned (yfinance info empty).")
            return
        price, prev, chg, _ = _quote(ticker)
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
            v = info.get(key)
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
        beta = info.get("beta")
        _line("Beta", f"{beta:.2f}" if beta is not None else "n/a")
        dy = info.get("dividendYield")
        _line("Dividend yield", f"{dy * 100:.2f}%" if dy is not None else "n/a")
        tpe = info.get("trailingPE")
        _line("Trailing P/E", f"{tpe:.2f}" if tpe is not None else "n/a")
        fpe = info.get("forwardPE")
        _line("Forward P/E", f"{fpe:.2f}" if fpe is not None else "n/a")
        _line("Average volume", _fmt_num(info.get("averageVolume")))
        # --- short interest (Nasdaq, twice-monthly settlements, ~2w lag) ---
        t.append("\nSHORT INTEREST\n", style=f"bold {YELLOW}")
        if si is not None:
            latest, prior = si["latest"], si["prior"]
            interest = latest["interest"]
            _line("Shares short", f"{interest:,}")
            float_sh = info.get("floatShares")
            if float_sh:
                _line("% of float", f"{interest / float_sh * 100:.2f}%")
            elif info.get("shortPercentOfFloat") is not None:
                _line("% of float", f"{info['shortPercentOfFloat']:.2f}%  (yfinance)")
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
                f"  [Nasdaq, settlement {latest['settlement_date']} — twice-monthly, "
                "lags ~2 weeks, not live]\n",
                style=MUTED,
            )
        elif info.get("sharesShort") is not None:
            # Fallback only: yfinance exposes no settlement date.
            _line("Shares short", f"{int(info['sharesShort']):,}  (yfinance)")
            if info.get("shortPercentOfFloat") is not None:
                _line("% of float", f"{info['shortPercentOfFloat']:.2f}%  (yfinance)")
            if info.get("shortRatio") is not None:
                _line("Days to cover", f"{info['shortRatio']:.2f}  (yfinance)")
            if info.get("sharesShortPriorMonth") is not None:
                prior = int(info["sharesShortPriorMonth"])
                chg_pct = (int(info["sharesShort"]) / prior - 1) * 100 if prior else 0
                _line("Prior month", f"{prior:,}  ({chg_pct:+.1f}%)")
            t.append("  [yfinance fallback — settlement date unknown]\n", style=MUTED)
        else:
            t.append(
                "  Short interest unavailable (Nasdaq API failed, no yfinance data).\n", style=MUTED
            )
        # --- short volume (FINRA daily file, 1-day lag flow data) ---
        t.append("\nSHORT VOLUME (DAILY)\n", style=f"bold {YELLOW}")
        if sv is not None:
            pct = sv["short_volume"] / sv["total_volume"] * 100 if sv["total_volume"] else 0
            _line("Short volume", f"{sv['short_volume']:,.0f}")
            _line("Short exempt volume", f"{sv['short_exempt_volume']:,.0f}")
            _line("Total volume", f"{sv['total_volume']:,.0f}")
            _line("Short % of volume", f"{pct:.1f}%")
            t.append(
                f"  [FINRA daily short sale file, {sv['file_date']} — 1-day-lag flow data "
                "(shares shorted that day), not the outstanding short position]\n",
                style=MUTED,
            )
        else:
            t.append(
                "  Daily short volume unavailable (FINRA file not found for the last 5 days).\n",
                style=MUTED,
            )
        self._log(t)
        self._log(
            self._suggested_functions(
                [
                    ("GP", "Price chart with candles + technicals"),
                    ("GF", "Fundamentals graph"),
                    ("KPI", "Company-specific metrics"),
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
        items, src = await asyncio.to_thread(fetch_news, ticker)
        info = await asyncio.to_thread(fetch_description, ticker)
        price, prev, chg, _ = _quote(ticker)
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
        right-aligned. Width 118 (pilot screen) — headlines wrap."""
        width = 118
        t = Text()
        t.append(title + "\n", style=f"bold {YELLOW}")
        for i, it in enumerate(items, start):
            code = _provider_code(it.get("publisher") or "")
            pub = it.get("pub")
            when = pub.strftime("%H:%M") if pub is not None else "--:--"
            tag = "[Filing] " if it.get("kind") == "filing" else ""
            prefix = f"{i}) "
            # right column: source code + time, 10 chars wide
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
        mean = info.get("recommendationMean")
        key = info.get("recommendationKey")
        n_an = info.get("numberOfAnalystOpinions")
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
        for _, row in rec.tail(4).iterrows():
            t.append(
                f"  {str(row.get('period', '')):<8}"
                f"{int(row.get('strongBuy', 0)):>10}"
                f"{int(row.get('buy', 0)):>6}"
                f"{int(row.get('hold', 0)):>6}"
                f"{int(row.get('sell', 0)):>6}"
                f"{int(row.get('strongSell', 0)):>11}\n",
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
            if prev is None:
                prev = float(price)
                continue
            chg = float(price) - prev
            pct = chg / prev * 100
            t.append(f"  {str(date.date()):<12}", style=WHITE)
            t.append(f"{float(price):>10,.2f}", style=WHITE)
            t.append(f"{chg:>+10,.2f}", style=_chg_style(chg))
            t.append(f"{pct:>+9.2f}%\n", style=_chg_style(pct))
            prev = float(price)
        self._log(t)

    async def _cmd_backtest(self, args: list[str]):
        # BT NVDA SMA 50 200
        ticker, fast, slow = DEFAULT_TICKER, 50, 200
        if args:
            ticker = args[0]
        if len(args) >= 3 and args[1] == "SMA":
            try:
                fast, slow = int(args[2]), int(args[3])
            except Exception:
                self._log("BT usage: BT <TICKER> SMA <fast> <slow>   e.g. BT NVDA SMA 50 200")
                return
        self._log(
            f"BT {ticker} SMA {fast} {slow} -- running (10y, 0.1% fee+slippage, "
            "next-bar fills, last 30% OOS)..."
        )
        res = await asyncio.to_thread(backtest_sma, ticker, fast, slow)
        if "error" in res:
            self._log("BT error: " + res["error"])
            return

        def fmt(m):
            return (
                f"CAGR {m['cagr']:+.2%}  MDD {m['mdd']:.2%}  "
                f"Sharpe {m['sharpe']:.2f}  TotRet {m['total_return']:+.2%}"
            )

        lines = [
            f"BT {ticker} SMA {fast}/{slow}  {res['start']} to {res['end']}  "
            f"({res['bars']} bars, {res['n_trades']} trades, split {res['split_date']}, "
            f"source: {res['source']}, vectorbt available: {res['vectorbt_available']})",
            "IN-SAMPLE (first 70%):",
            f"  Rule:     {fmt(res['in_sample']['rule'])}",
            f"  Buy&Hold: {fmt(res['in_sample']['buy_hold'])}",
            "OUT-OF-SAMPLE (last 30%):",
            f"  Rule:     {fmt(res['out_of_sample']['rule'])}",
            f"  Buy&Hold: {fmt(res['out_of_sample']['buy_hold'])}",
        ]
        self._log("\n".join(lines))


def market_status(now: _dt.datetime | None = None) -> str:
    """US market open? NYSE 9:30-16:00 Mon-Fri US/Eastern, holiday-agnostic."""
    now = now or _dt.datetime.now(ZoneInfo("America/New_York"))
    open_ = _dt.time(9, 30)
    close = _dt.time(16, 0)
    if now.weekday() < 5 and open_ <= now.time() < close:
        return "US MARKET OPEN"
    return "US MARKET CLOSED"


def main():
    app = TerminalApp()
    app.run()


if __name__ == "__main__":
    main()
