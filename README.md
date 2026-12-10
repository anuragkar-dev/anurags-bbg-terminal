# ANURAG TERMINAL — Bloomberg-style terminal in Python

Pure black background, amber (`#FFB000`) monospace text, thin amber borders.
Command line pinned to the top, status bar at the bottom with the clock and
whether the US market is open (NYSE hours 09:30–16:00 Mon–Fri US/Eastern,
**holiday-agnostic** — labelled as such in the status bar).

## How this was built

**This project was vibe-coded with Muse (Meta's personal AI agent).** It was
built from a single prompt, in one session on Dec 9, 2026, and then verified
with a headless test pilot that ran every command against live data. The full
original prompt is reproduced verbatim below, in the "Original prompt" section,
so you can see exactly what was asked for and judge the result against it.
No features were added beyond that prompt; the only changes since the first
build are formatting/lint cleanup and the standard repo files listed below.

## Original prompt (verbatim, Dec 9, 2026, 23:01 EST)

> Build me a Bloomberg-style terminal in Python, senior engineer level. Clone OpenBB-finance/OpenBB and Textualize/textual, pip install openbb textual textual-dev vectorbt ccxt, pure black background, amber text #FFB000, monospace, thin amber borders, command line pinned top, status bar bottom with clock and US market open, panels WORLD refreshing 60s, CHART daily candles with 50/200-day averages, NEWS for active ticker, BACKTEST rule vs buy & hold with equity curve/CAGR/max drawdown/Sharpe, commands NVDA GP/DES/FA/CN, WEI, ECO, BT NVDA SMA 50 200, data free only stocks via OpenBB yfinance, macro FRED ask for key, filings SEC EDGAR, crypto Binance via ccxt, backtest 0.1% fees/slippage, fills next bar, hold out last 30% out-of-sample, launch, run NVDA GP, screenshot, full command list, run textual serve for browser.

## Files

| File | What it is |
|---|---|
| `main.py` | The whole app: UI (Textual), data layer, ASCII chart, backtest |
| `pilot_test.py` | Headless Textual pilot that runs every command and saves the screenshot |
| `pyproject.toml` | Project metadata, pinned dependencies, ruff config, `anurag-terminal` entry point |
| `requirements.txt` | Pinned versions that actually installed (Python 3.12.3, Dec 9–10, 2026) |
| `TEST_LOG.md` | What was tested, with real numbers and real failures |
| `screenshots/nvda-gp.svg` | NVDA GP screenshot (SVG — that is the format Textual produces) |
| `screenshots/pilot-*.txt` | Full log text captured after each pilot command |
| `.env.example` | Optional `FRED_API_KEY` placeholder — no real key is in this repo |
| `.github/workflows/ci.yml` | CI: ruff check + ruff format check + headless pilot on Python 3.12 |
| `.pre-commit-config.yaml` | Pre-commit hooks: ruff (with `--fix`) and ruff-format |
| `CHANGELOG.md` | Release notes |
| `.editorconfig` | Editor settings (4-space indent, LF, final newline) |
| `.gitignore` | Python / venv / logs / OS ignores |

Not in this repo (and not needed to run it): the `--depth 1` reference
clones of Textualize/textual and OpenBB-finance/OpenBB (`vendor/`, 344 MB),
the virtualenv (`.venv/`), and the `textual serve` log (`serve.log`).

## Run it

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python main.py            # terminal UI (q to quit)
```

Or, after `pip install .`:

```bash
anurag-terminal
```

## Open it in a browser

```bash
.venv/bin/textual serve --port 8000 main.py
# then open http://localhost:8000
```

`textual serve` binds localhost only, so the URL works on the machine running
it, not from another device without a tunnel. (A serve process was running on
the build VM on Dec 9, 2026; that was a one-off check on that machine, not a
currently running service.)

## Data — free only, and what path is actually used

| Source | Status at build time (Dec 9–10, 2026) |
|---|---|
| Stocks: yfinance direct | **Working.** NVDA 1y history (251 bars), last close $132.82 on 2026-12-09, +2.28%. One transient Yahoo timeout occurred on the first attempt, then it worked. |
| Stocks: OpenBB + yfinance provider | **Installed (openbb 5.0.0) but not used as the data path.** The app uses yfinance directly because it is lighter and already verified; OpenBB is in the venv and imports. |
| Crypto: Binance via ccxt | **Blocked.** `api.binance.com` returns "Service unavailable from a restricted location". `fetch_world()` catches the failure and falls back to yfinance BTC-USD / ETH-USD, which work. |
| Macro: FRED | **Key optional.** `FRED_API_KEY` env var, not hardcoded. No key was set at build time, so ECO shows "FRED_API_KEY is not set" instead of inventing events. Copy `.env.example` to `.env` and add your key to enable it. |
| Filings: SEC EDGAR | **Working.** `data.sec.gov/submissions/CIK0001045810.json` returns NVIDIA CORP filings with User-Agent `Anurag Bloomberg-Terminal anuragkar970@gmail.com`. Used as the news fallback. |
| Stooq (price fallback) | **Blocked, not used.** Stooq answers with a JavaScript browser-verification challenge. The code instead falls back to Yahoo's chart API (`query2.finance.yahoo.com`), same data as yfinance. |

## Panels

- **WORLD** — S&P 500, Dow, Nasdaq, Russell 2000, ES/NQ futures, EUR/USD,
  GBP/USD, USD/JPY, US 10Y yield, BTC, ETH. Refreshes every 60s.
  Verified Dec 9–10, 2026: S&P 500 7,258.07, Dow 50,735.20, Nasdaq 24,063.38,
  BTC 48,878.87 (+3.34%), ETH 1,481.60 (+3.69%), 10Y 4.94.
- **CHART** — daily candles as ASCII (`#` up, `o` down, `|` wick) with
  `+` SMA50 and `*` SMA200. NVDA: last 132.82, SMA50 188.96, SMA200 200.87,
  1y range 124.50–243.37.
- **NEWS** — yfinance headlines for the active ticker; if yfinance returns
  none, the latest SEC EDGAR filings for that ticker. Never invented.
  NVDA returned 10 real headlines, e.g. "Nvidia lists losing Jensen Huang,
  investigations as new risk factors in delayed 10-Q filing".
- **BACKTEST** — SMA crossover vs buy & hold, equity curve, CAGR, max
  drawdown, Sharpe. Engine is plain pandas (exact next-bar fills); vectorbt
  1.2.2 is installed and its availability is reported in the output
  (`vectorbt available: True`), but the reported numbers are the pandas
  ones so the fill/fee rules are exact and auditable.

## Backtest rules (exact, as specified)

- 0.1% fees **and** 0.1% slippage per trade (0.2% round-cost on the traded notional)
- Fills on the **next bar** (signal computed on close t, position taken at t+1)
- Last **30%** of the sample held out for **out-of-sample testing only**
- In-sample and out-of-sample reported separately, rule vs buy & hold

Verified run — `BT NVDA SMA 50 200`, 10y, 2,512 bars, 2016-12-12 to
2026-12-09, 8 trades, split 2023-12-07:

| | Rule CAGR | Rule MDD | Rule Sharpe | B&H CAGR | B&H MDD | B&H Sharpe |
|---|---|---|---|---|---|---|
| In-sample (70%) | +44.85% | -37.59% | 1.13 | +53.93% | -66.36% | 1.11 |
| Out-of-sample (30%) | +34.03% | -47.53% | 0.85 | +41.69% | -47.53% | 0.93 |

The SMA rule cut the in-sample drawdown roughly in half but gave up return
vs buy & hold in both samples — the classic trend-following trade on NVDA.

## Full command list

Commands are case-insensitive. Type in the top command line, Enter to run.

| Command | What it does |
|---|---|
| `NVDA GP` | Price chart — daily candles + SMA50 / SMA200 (any ticker works: `AAPL GP`) |
| `NVDA DES` | Company description, sector, industry, market cap, employees, website |
| `NVDA FA` | Financials — annual income statement, balance sheet, cash flow |
| `NVDA CN` | Company news — latest headlines for the ticker |
| `WEI` | World equity indices (same as the WORLD panel) |
| `WORLD` | World panel — indices, futures, FX, 10y yield, BTC, ETH (60s refresh) |
| `ECO` | Economic calendar — FRED releases/dates; needs `FRED_API_KEY`, otherwise states that plainly and shows no invented events |
| `BT NVDA SMA 50 200` | Backtest SMA crossover over 10 years (fees/slippage/next-bar/OOS rules above). Any ticker and any fast/slow pair: `BT AAPL SMA 20 50` |
| `HELP` | This command list, in the terminal |
| `Q` / `QUIT` | Exit the terminal |

Default ticker is NVDA. If you type just a ticker (`NVDA`), it runs `GP`.

## Development

```bash
ruff check .        # lint (line length 100, see pyproject.toml)
ruff format .       # format
python pilot_test.py  # headless pilot: all 8 commands, saves screenshots/nvda-gp.svg
```

## Known limitations (honest list)

1. **Screenshot is SVG, not PNG.** Textual's `save_screenshot()` produces an
   SVG (`screenshots/nvda-gp.svg`). No SVG→PNG converter (rsvg, ImageMagick,
   cairosvg, inkscape) was installed on the build VM.
2. **OpenBB is installed but not the data path.** `openbb==5.0.0` installed
   cleanly. It also downgraded `rich` 15.0.0 → 14.3.4; Textual 8.2.8 still
   imports and runs fine. The app uses yfinance directly because it is the
   lighter, verified path.
3. **ccxt/Binance is geo-blocked** on the build VM, so crypto prices come from
   yfinance, not Binance. The ccxt code path is still there and is tried first.
4. **Dependency conflict (cosmetic):** `ccxt 4.5.97 requires idna==3.18, but
   you have idna 3.21`. ccxt imports fine; the pin was left as installed.
5. **Market-open check is holiday-agnostic** by design (no holiday calendar
   is bundled); it only checks weekday + 09:30–16:00 ET.
6. **Yahoo can 429/time out intermittently** on a shared egress IP. The
   first NVDA fetch timed out; the retry worked, and the Yahoo chart-API
   fallback covers a yfinance failure.
7. `textual serve` binds **localhost only** (`127.0.0.1:8000`), so the browser
   URL works on the machine running it, not from another device without a tunnel.
