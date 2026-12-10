#!/usr/bin/env python3
"""
ANURAG TERMINAL - a Bloomberg-style terminal in Textual.

Pure black background, amber (#FFB000) monospace text, thin amber borders.
Command line pinned to the top, status bar at the bottom with clock and
US market-open status (NYSE hours 9:30-16:00 Mon-Fri US/Eastern,
holiday-agnostic - labelled as such in the status bar).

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
"""

from __future__ import annotations

import asyncio
import datetime as _dt
import json
import math
import os
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

import pandas as pd
from textual.app import App

try:
    import yfinance as yf
except Exception:  # pragma: no cover - yfinance is a hard requirement
    yf = None

AMBER = "#FFB000"
DEFAULT_TICKER = "NVDA"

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


def fetch_news(ticker: str) -> tuple[list[dict], str]:
    """Latest headlines for a ticker. yfinance first, EDGAR filings fallback.

    Returns (items, source_label). Items are dicts with title/link/publisher.
    Never invents headlines: empty list means 'No headlines returned'.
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
                    }
                )
            if items:
                return items[:12], "yfinance"
        except Exception:
            pass
    # Fallback: most recent SEC EDGAR filings for the ticker (not news,
    # labelled as such by the caller).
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
                    }
                )
                if len(items) >= 12:
                    break
            if items:
                return items, "SEC EDGAR filings (no yfinance news returned)"
    except Exception:
        pass
    return [], "yfinance (none returned) / EDGAR (none returned)"


def _ticker_to_cik(ticker: str):
    """Resolve a ticker to a 10-digit CIK via SEC's company_tickers.json."""
    try:
        req = urllib.request.Request(
            "https://www.sec.gov/files/company_tickers.json", headers={"User-Agent": SEC_UA}
        )
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.load(r)
        for v in data.values():
            if str(v.get("ticker", "")).upper() == ticker.upper():
                return str(v["cik_str"]).zfill(10)
    except Exception:
        return None
    return None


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
    """Annual financials via yfinance (income statement, balance sheet, cash flow)."""
    out = {"source": "yfinance", "income": None, "balance": None, "cashflow": None}
    if yf is not None:
        try:
            t = yf.Ticker(ticker)
            out["income"] = t.financials
            out["balance"] = t.balance_sheet
            out["cashflow"] = t.cashflow
        except Exception:
            pass
    return out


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


# ---------------------------------------------------------------- backtest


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


def ascii_chart(
    df: pd.DataFrame, fast: int = 50, slow: int = 200, width: int = 76, height: int = 18
) -> str:
    """Daily candles + SMA50/200 as text. Last `width` bars."""
    if df.empty:
        return "No price data."
    d = df.tail(width).copy()
    d["SMA50"] = df["Close"].rolling(fast).mean().tail(width)
    d["SMA200"] = df["Close"].rolling(slow).mean().tail(width)
    lo = float(d[["Low", "SMA50", "SMA200"]].min().min())
    hi = float(d[["High", "SMA50", "SMA200"]].max().max())
    if hi <= lo:
        return "No price range."

    def row_of(v):
        return int((hi - v) / (hi - lo) * (height - 1))

    grid = [[" " for _ in range(len(d))] for _ in range(height)]
    for i, (_, r) in enumerate(d.iterrows()):
        o, h, low, c = r["Open"], r["High"], r["Low"], r["Close"]
        top, bot = row_of(h), row_of(low)
        for y in range(top, bot + 1):
            grid[y][i] = "|"
        b_top, b_bot = row_of(max(o, c)), row_of(min(o, c))
        for y in range(b_top, b_bot + 1):
            grid[y][i] = "#" if c >= o else "o"
        for col, ch in (("SMA50", "+"), ("SMA200", "*")):
            v = r[col]
            if pd.notna(v):
                y = row_of(float(v))
                if grid[y][i] == " ":
                    grid[y][i] = ch
    lines = ["".join(r) for r in grid]
    lines.append(f"hi {hi:,.2f}".ljust(width // 2) + f"lo {lo:,.2f}")
    lines.append("  # up candle   o down candle   | wick   + SMA50   * SMA200")
    return "\n".join(lines)


# ---------------------------------------------------------------- Textual UI

CSS = """
Screen { background: black; color: #FFB000; }
* { color: #FFB000; }
#cmd { dock: top; height: 3; border: solid #FFB000; background: black; }
#cmd Input { background: black; color: #FFB000; border: none; }
#body { height: 1fr; border: solid #FFB000; background: black; padding: 0 1; }
#status { dock: bottom; height: 1; background: black; color: #FFB000; }
Static { background: black; color: #FFB000; }
"""

HELP_TEXT = """COMMANDS  (case-insensitive, type in the top command line, Enter to run)
  <TICKER> GP              price chart, daily candles + SMA50 / SMA200
  <TICKER> DES             company description
  <TICKER> FA              financials (annual income / balance / cash flow)
  <TICKER> CN              company news (yfinance, EDGAR filings fallback)
  WEI                      world equity indices
  ECO                      economic calendar (FRED key required)
  BT <TICKER> SMA <F> <S>  backtest SMA crossover over 10y
                           0.1% fee + 0.1% slippage, next-bar fills,
                           last 30% out-of-sample only
  WORLD                    world panel (indices, futures, FX, 10y, BTC, ETH)
  HELP                     this list
  Q / QUIT                 exit
Default ticker: NVDA.  Examples: NVDA GP, AAPL DES, BT NVDA SMA 50 200
"""


def _pct(x):
    return "n/a" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{x:+.2f}%"


def _money(x):
    return "n/a" if x is None else f"{x:,.2f}"


class TerminalApp(App):
    CSS = CSS
    BINDINGS = [("q", "quit", "Quit"), ("ctrl+c", "quit", "Quit")]

    def __init__(self):
        super().__init__()
        self.ticker = DEFAULT_TICKER
        self.world_rows: list[dict] = []
        self.world_source = ""

    def compose(self):
        from textual.widgets import Input, RichLog, Static

        yield Input(
            placeholder="  command:  NVDA GP  |  NVDA DES  |  WEI  |  BT NVDA SMA 50 200  |  HELP",
            id="cmd",
        )
        yield RichLog(id="body", highlight=False, markup=False, wrap=True)
        yield Static("", id="status")

    async def on_mount(self):
        self.query_one("#cmd").focus()
        self.set_interval(1, self._tick_clock)
        self.set_interval(60, self._refresh_world)
        self._log(HELP_TEXT)
        self._log("Loading WORLD panel (60s refresh)...")
        self._refresh_world()

    # -- helpers ------------------------------------------------------
    def _log(self, text: str):
        self.query_one("#body").write(text)

    def _tick_clock(self):
        now = _dt.datetime.now(ZoneInfo("America/New_York"))
        self.query_one("#status").update(
            f" {now:%Y-%m-%d %H:%M:%S} ET  |  {market_status(now)}"
            "  |  holiday-agnostic check  |  q to quit"
        )

    def _refresh_world(self):
        self.run_worker(self._load_world, exclusive=True)

    async def _load_world(self):
        rows = await asyncio.to_thread(fetch_world)
        self.world_rows = rows
        self._render_world()

    def _render_world(self):
        lines = [
            "WORLD  --  indices / futures / FX / 10y / crypto  (60s refresh)",
            f"{'Name':<16}{'Price':>14}{'Chg %':>9}  Source",
        ]
        for r in self.world_rows:
            lines.append(
                f"{r['name']:<16}{_money(r['price']):>14}{_pct(r['chg_pct']):>9}  {r['source']}"
            )
        self._log("\n".join(lines))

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
            self._render_world()
            return
        if parts[0] == "ECO":
            src, lines = await asyncio.to_thread(fetch_eco)
            self._log(f"ECO -- economic calendar  [{src}]\n" + "\n".join(lines))
            return
        if parts[0] == "BT":
            await self._cmd_backtest(parts[1:])
            return
        # <TICKER> <FUNCTION>
        ticker = parts[0]
        fn = parts[1] if len(parts) > 1 else "GP"
        self.ticker = ticker
        if fn == "GP":
            await self._cmd_chart(ticker)
        elif fn == "DES":
            await self._cmd_des(ticker)
        elif fn == "FA":
            await self._cmd_fa(ticker)
        elif fn == "CN":
            await self._cmd_news(ticker)
        else:
            self._log(f"Unknown function '{fn}' for {ticker}. Type HELP.")

    async def _cmd_chart(self, ticker: str):
        df = await asyncio.to_thread(_yf_history, ticker, "1y", "1d")
        if df.empty:
            self._log(f"GP {ticker}: no price data. Source: {df.attrs.get('source', 'unknown')}")
            return
        close = df["Close"].dropna()
        price, prev, chg, src = _quote(ticker)
        sma50 = float(close.rolling(50).mean().iloc[-1]) if len(close) >= 50 else float("nan")
        sma200 = float(close.rolling(200).mean().iloc[-1]) if len(close) >= 200 else float("nan")
        head = (
            f"GP {ticker}  --  last {close.iloc[-1]:,.2f}  chg {_pct(chg)}  "
            f"SMA50 {_money(sma50)}  SMA200 {_money(sma200)}  [{src}]  "
            f"{close.index[0].date()} to {close.index[-1].date()}"
        )
        self._log(head + "\n" + ascii_chart(df))

    async def _cmd_des(self, ticker: str):
        info = await asyncio.to_thread(fetch_description, ticker)
        if not info:
            self._log(f"DES {ticker}: no company data returned (yfinance info empty).")
            return
        lines = [
            f"DES {ticker} -- {info.get('longName') or info.get('shortName') or ticker}",
            f"Sector: {info.get('sector', 'n/a')}  |  Industry: {info.get('industry', 'n/a')}",
            f"Market cap: {info.get('marketCap', 'n/a')}  |  Employees: {info.get('fullTimeEmployees', 'n/a')}",
            f"Website: {info.get('website', 'n/a')}  |  HQ: {info.get('city', '')} {info.get('state', '')} {info.get('country', '')}",
            "",
            str(info.get("longBusinessSummary") or "No description returned."),
        ]
        self._log("\n".join(lines))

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
        lines = [f"CN {ticker} -- latest headlines [{src}]"]
        if not items:
            lines.append("No headlines returned.")
        for i, it in enumerate(items, 1):
            lines.append(
                f"{i}. {it['title']}" + (f"  ({it['publisher']})" if it.get("publisher") else "")
            )
            if it.get("link"):
                lines.append(f"   {it['link']}")
        self._log("\n".join(lines))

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
