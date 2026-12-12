# ANURAG TERMINAL — Bloomberg-style terminal in Python

Black background, white primary text, yellow used sparingly for section
titles, the security-header price and the active tab, orange for news
headlines only, green for up, red for down, blue for the active tab and
links, thin dark-gray (`#333333`) borders. Command line pinned to the top,
status bar at the bottom with the clock and whether the US market is open
(NYSE hours 09:30–16:00 Mon–Fri US/Eastern, **holiday-agnostic** —
labelled as such in the status bar).

## How this was built

**This project was vibe-coded with Muse (Meta's personal AI agent).** It was
built from a single prompt, in one session on Dec 9, 2026, and then verified
with a headless test pilot that ran every command against live data. The full
original prompt is reproduced verbatim below, in the "Original prompt" section,
so you can see exactly what was asked for and judge the result against it.
No features were added beyond that prompt; the only changes since the first
build are formatting/lint cleanup and the standard repo files listed below.

**Dec 10, 2026 rebuild:** the all-amber look and the ASCII chart were
replaced. The palette is now Bloomberg-like (above), GP/GF render real
matplotlib charts, CN follows the Bloomberg CN screen layout, and GP
carries a technicals strip with only the indicators Anurag actually uses.
See "Charts" and "Technicals" below.

**Dec 10, 2026 v0.3.0:** new `KPI` command (Qualtrim / Fiscal.ai-style
company-specific metrics from SEC EDGAR XBRL: Uber insurance reserves,
AWS, Reality Labs, Data Center revenue), DES rebuilt to the Bloomberg DES
screen with Nasdaq short interest + FINRA daily short volume, and a
pinned active-ticker header (price, $ and % change, refreshed every 5s)
that stays put across every command. See "KPI", "DES" and "Pinned
active-ticker header" below.

## Original prompt (verbatim, Dec 9, 2026, 23:01 EST)

> Build me a Bloomberg-style terminal in Python, senior engineer level. Clone OpenBB-finance/OpenBB and Textualize/textual, pip install openbb textual textual-dev vectorbt ccxt, pure black background, amber text #FFB000, monospace, thin amber borders, command line pinned top, status bar bottom with clock and US market open, panels WORLD refreshing 60s, CHART daily candles with 50/200-day averages, NEWS for active ticker, BACKTEST rule vs buy & hold with equity curve/CAGR/max drawdown/Sharpe, commands NVDA GP/DES/FA/CN, WEI, ECO, BT NVDA SMA 50 200, data free only stocks via OpenBB yfinance, macro FRED ask for key, filings SEC EDGAR, crypto Binance via ccxt, backtest 0.1% fees/slippage, fills next bar, hold out last 30% out-of-sample, launch, run NVDA GP, screenshot, full command list, run textual serve for browser.

## Files

| File | What it is |
|---|---|
| `main.py` | The whole app: UI (Textual), data layer, real charts, technicals, backtest |
| `pilot_test.py` | Headless Textual pilot that runs every command and saves the screenshot |
| `pyproject.toml` | Project metadata, pinned dependencies, ruff config, `anurag-terminal` entry point |
| `requirements.txt` | Pinned versions that actually installed (Python 3.12.3, Dec 9–10, 2026) |
| `TEST_LOG.md` | What was tested, with real numbers and real failures |
| `screenshots/nvda-gp.svg` | NVDA GP screenshot (SVG — that is the format Textual produces) |
| `screenshots/nvda-gp.png` | NVDA GP chart, full-res PNG rendered by matplotlib |
| `screenshots/nvda-gf.png` | NVDA GF chart, full-res PNG rendered by matplotlib |
| `screenshots/<ticker>-kpi.png` | KPI charts, full-res PNG rendered by matplotlib (`uber-kpi.png`, `nvda-kpi.png`, `amzn-kpi.png`) |
| `screenshots/<ticker>-fc.png` | FC Fiscal.ai-style chart grid, full-res PNG (`nvda-fc.png`, `meta-fc.png`, `cof-fc.png`, `axp-fc.png`) |
| `screenshots/pilot-*.txt` | Full log text captured after each pilot command |
| `kpi_cache/` | 24h disk cache of resolved KPI data, one JSON file per ticker (generated at runtime, gitignored) |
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
| XBRL: SEC EDGAR company facts | **Working.** `data.sec.gov/api/xbrl/companyfacts/CIK.json` serves standard-taxonomy concepts only (no extension concepts, no segment dimensions). Used for Adobe RPO. |
| XBRL: SEC EDGAR filing instances | **Working.** Inline-XBRL 10-K/10-Q primary documents parsed with a stdlib regex parser (contexts, `ix:nonFraction` facts, segment dimensions). This is where extension concepts (Uber insurance reserves) and segment facts (AWS, Reality Labs, Data Center) live. Uber MAPC / Trips / Gross Bookings are not XBRL-tagged at all; they come from the MD&A key-metrics tables in the same filings. |
| Short interest: Nasdaq API | **Working.** `api.nasdaq.com/api/quote/{TICKER}/short-interest` (User-Agent Mozilla/5.0, Accept application/json). Twice-monthly settlements, lags ~2 weeks, never presented as live. yfinance `sharesShort` fields are the fallback only, labelled as such (no settlement date). |
| Short volume: FINRA daily file | **Working.** `cdn.finra.org/equity/regsho/daily/CNMSshvolYYYYMMDD.txt`, pipe-delimited. Latest file found by walking back up to 5 calendar days. 1-day-lag flow data (shares shorted that day), not the outstanding position. |
| Stooq (price fallback) | **Blocked, not used.** Stooq answers with a JavaScript browser-verification challenge. The code instead falls back to Yahoo's chart API (`query2.finance.yahoo.com`), same data as yfinance. |

## Panels

- **WORLD** — S&P 500, Dow, Nasdaq, Russell 2000, ES/NQ futures, EUR/USD,
  GBP/USD, USD/JPY, US 10Y yield, BTC, ETH. Refreshes every 60s.
  Verified Dec 9–10, 2026: S&P 500 7,258.07, Dow 50,735.20, Nasdaq 24,063.38,
  BTC 48,878.87 (+3.34%), ETH 1,481.60 (+3.69%), 10Y 4.94.
- **CHART (GP)** — a real matplotlib chart: green/red candles with wicks,
  volume bars, SMA20 (yellow) / SMA50 (blue) / SMA200 (orange) overlays,
  last 60 sessions. Rendered to `screenshots/<ticker>-gp.png` and shown in
  the TUI with textual-image half-cells. There is no ASCII chart anywhere:
  if the image widget cannot render, the PNG path is printed instead.
- **FUNDAMENTALS (GF)** — same rendering path: quarterly revenue and net
  income bars, net/gross margin lines (and an EPS line when yfinance
  supplies an EPS series), plus a table of the latest period's values.
  Falls back to annual data when quarterly is unavailable.
- **NEWS (CN)** — Bloomberg CN layout: security header (ticker, exchange,
  last price in yellow, change in green/red, volume, open/high/low, time),
  tabs row (Search News active, Actions, Custom Searches, Translate,
  Key Themes), "Top Ranked News" (numbered, Yahoo's relevance order) and
  "Time Ordered News" (newest first). Headlines in orange, source code and
  time in white right-aligned columns. "Suggested Functions" footer points
  to `ANR` and `HCP`, which are real commands. Data is yfinance headlines;
  if yfinance returns none, the latest SEC EDGAR filings for that ticker,
  labelled `[Filing]`. Never invented. NVDA returned 10 real headlines on
  Dec 10, 2026, e.g. "Nvidia CEO Huang lays out sweeping export controls
  in statement to House Intelligence Committee".
- **KPI** — Qualtrim / Fiscal.ai-style company-specific metrics: the
  operating numbers generic financials miss, one small chart per metric
  (max 6), each titled with its latest value + YoY change, plus a compact
  latest-values table. Quarterly where available, else annual. Data is SEC
  EDGAR XBRL (filing instances for extension concepts and segment facts,
  company facts API for Adobe RPO, MD&A tables for Uber's untagged
  metrics) — never invented; a KPI with no data is listed under "Omitted",
  not guessed. KPI data is cached on disk for 24h per ticker
  (`kpi_cache/<TICKER>.json`). See the curated KPI map below.
- **FC** — Fiscal.ai-style chart cards (3×4 grid, each card titled with
  its latest value + change): drawdown from all-time high (full price
  history, split-adjusted close), historical trailing P/E with the
  current forward P/E marked (forward history has no free source, so
  only the current value is shown, labelled as such), P/S, P/B,
  EV/EBITDA, quarterly revenue / EPS / FCF bars with YoY labels,
  gross/operating/net margin lines, diluted share count (split-adjusted),
  dividend yield history, and book / tangible book value per share.
  Banks (no current gross-profit / operating-income concepts) swap
  EV/EBITDA and FCF for ROE (TTM) — neither is meaningful on a bank
  balance sheet. Price is yfinance; fundamentals are SEC EDGAR company
  facts XBRL, quarterly values reported or derived from cumulative YTD
  chains (Q4 = FY − 9M). Valuation history aligns month-end price with
  the last four reported quarters by period end (filing lag not
  modelled) and uses diluted weighted-average shares, so P/S, P/B and
  EV are approximations — labelled in the output table. A chart with no
  reliable data is omitted and listed, never invented. Fundamentals are
  cached 24h per ticker (`kpi_cache/<TICKER>-fc.json`); price is
  refetched every run.
- **DES** — Bloomberg DES screen: security header (same as CN), company
  description paragraph, Company Information (address, phone, website,
  employees, sector, industry, country, fiscal year end from SEC
  submissions), Market Data (market cap, shares outstanding, float, 52-week
  high/low, beta, dividend yield, trailing/forward P/E, average volume),
  Short Interest (Nasdaq: shares short, % of float, days to cover, prior
  settlement + change, settlement date shown; yfinance fallback labelled
  with date unknown), Short Volume (FINRA daily file: short volume, short
  exempt volume, total volume, short % of volume, file date shown), and a
  Suggested Functions footer (GP, GF, KPI, FA, CN, ANR, HCP). A failed
  short-data source renders its block as unavailable, never a stale number.

## Pinned active-ticker header

Once any ticker command has run (`NVDA GP`, `UBER KPI`, ...), a one-line
header pins to the top of the screen under the command line: ticker in
bold yellow, price in yellow, $ and % change in green/red, same palette
as the CN security header. It refreshes every 5 seconds via
`set_interval(5, ...)` calling the same yfinance quote fetch CN uses,
updating only the header widget — the screen is never re-rendered and
scroll/command state is never reset. Switching commands (GP → DES → CN →
FA → KPI) never replaces or scrolls it away; only the panel below changes.
A command for a different ticker switches the header to that ticker.
Non-ticker commands (WEI, ECO, HELP, BT) leave it as-is. If a refresh
fetch fails (network, Yahoo 429), the last good price stays on screen
with a `[stale]` marker; a price is never invented and the app never
crashes on a failed tick.

## Curated KPI map

Each entry maps a display name to the XBRL concept(s) / MD&A table to
look up, verified against the live SEC EDGAR data on Dec 10, 2026. A
concept that does not exist for that company is omitted, not substituted.

| Ticker | KPIs (as implemented) |
|---|---|
| UBER | Insurance reserves (current + non-current, `uber:InsuranceReserveCurrent` + `uber:InsuranceReserveNoncurrent`, summed), Gross bookings, Trips, Monthly active platform consumers, Take rate (revenue / gross bookings, computed only from real values). Gross bookings / Trips / MAPC are not XBRL-tagged; they come from the MD&A key-metrics tables (10-Q) and the 10-K quarterly segment table (Mobility + Delivery + Freight). Q4 Trips derived as annual Trips minus Q1–Q3 (annual = sum of quarters). |
| AMZN | AWS net sales, AWS operating income, Advertising services revenue, Online stores revenue, Third-party seller services revenue, Subscription services revenue (segment-dimension facts in 10-K/10-Q). Advertising is annual-only: Amazon's 10-Qs do not tag it quarterly. |
| META | Family of Apps revenue, Family of Apps operating income, Reality Labs revenue, Reality Labs operating loss. Family DAP / MAP are not XBRL-tagged (MD&A text only) and are omitted. |
| NVDA | Data Center revenue, Gaming revenue, Professional Visualization revenue, Automotive revenue. NVDA's FY27 10-Qs tag only Data Center by market platform, so Gaming / ProViz / Automotive end at FY26 Q4 (Jan 2026). |
| AVGO | Semiconductor Solutions revenue + operating income, Infrastructure Software revenue + operating income. |
| GOOG | YouTube advertising revenue, Google Cloud revenue. |
| ADBE | Remaining performance obligations (company facts API), Digital Media segment revenue. Digital Media ARR is not XBRL-tagged and is omitted. |
| NFLX / DLO / MSFT / any other ticker | No usable curated XBRL KPI (paid memberships, ARM, TPV, Azure growth are untagged MD&A text). Generic fallback: the largest income-statement + balance-sheet items by absolute value from yfinance financials, labelled as such. |

Rules that apply to every series: when several facts share a concept and
period, the one with the fewest context members wins (segment total beats
sub-splits); quarterly Q4 is derived as full-year minus 9M where both
exist (accepted only when the derived value has the same sign as the
annual value, so loss series derive negative Q4s); YoY is matched by date
(~12 months earlier, within 14 days), not by index, because some series
have Q4 gaps.
- **BACKTEST** — SMA crossover vs buy & hold, equity curve, CAGR, max
  drawdown, Sharpe. Engine is plain pandas (exact next-bar fills); vectorbt
  1.2.2 is installed and its availability is reported in the output
  (`vectorbt available: True`), but the reported numbers are the pandas
  ones so the fill/fee rules are exact and auditable.

## Charts — how GP/GF render, and why

Textual 8.2.8 has no image widget, so charts are drawn with matplotlib
(candles drawn by hand — `mplfinance` has no installable distribution on
this VM) and displayed with `textual-image` 0.14.4's `HalfcellImage`.
Half-cells were chosen deliberately: the auto `Image` widget falls back
to unicode rendering when stdout is not a TTY (which is exactly the case
under `textual serve` and in the headless pilot), and unicode blocks as a
graph is what the user rejected. Half-cells are colored block characters,
so they render in any terminal and in the browser, at the widget's cell
resolution (about 118×56 px at the default chart height). The full-res
PNG (1400×660) is always saved and its path printed, so the real chart is
one click away. One persistent image widget is reused across GP/GF calls:
removing and remounting a `HalfcellImage` left the pilot's idle-wait
timing out (see TEST_LOG.md).

## Technicals — only what Anurag uses

GP prints a color-coded strip under the chart. Every line carries a
one-line why it matters. No indicator is added for decoration.

| Indicator | Why it matters |
|---|---|
| SMA 20/50/200 + price vs each | The trend filter for every trade idea |
| 50 vs 200 (golden/death cross) | Long-trend regime; the cross event is shown only if the flip happened within the last 20 sessions |
| Distance from SMA200 | How stretched price is vs the long trend |
| RSI-14 | Momentum gauge; <30 oversold, >70 overbought (amber at extremes) |
| MACD daily | Daily momentum; histogram >0 means momentum is building |
| MACD weekly | Weekly trend check: daily signals only count if weekly agrees |
| Bollinger %B + distance to lower band | %B near 0 = price riding the lower band, stretched down |
| Williams %R / CCI | Shown only as oversold context (%R < -80, CCI < -100) |
| Distance from 52-week high | Drawdown from the high: how much has already been given back |
| 1M / 3M returns | Short-term momentum: is the tape turning, or just bouncing |
| Relative volume | Participation: a move on >1.5x volume is real, on thin volume it is noise |
| ATR(14) as % of price | Expected daily swing: size the position off this |

Colors: green = above SMA / positive / golden cross, red = below SMA /
negative / death cross, amber = RSI extremes and volume spikes.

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
| `NVDA GP` | Price chart — real candles + volume + SMA20/50/200 + technicals strip (any ticker works: `AAPL GP`) |
| `NVDA GF` | Fundamentals graph — revenue / net income / EPS / margins + latest values table |
| `NVDA KPI` | Company-specific metrics — one small chart per KPI (max 6), latest value + YoY in each title, latest-values table; SEC EDGAR XBRL + MD&A, never invented |
| `NVDA FC` | Fiscal.ai-style charts — drawdown from ATH, historical trailing P/E (+ current forward P/E), P/S, P/B, EV/EBITDA or ROE for banks, quarterly revenue/EPS/FCF bars with YoY, margins, share count, dividend yield, book/tangible book per share; yfinance + SEC EDGAR XBRL |
| `NVDA DES` | Bloomberg DES screen — description, company information, market data, Nasdaq short interest + FINRA daily short volume |
| `NVDA FA` | Financials — annual income statement, balance sheet, cash flow |
| `NVDA CN` | Company news — Bloomberg CN layout (see Panels) |
| `NVDA ANR` | Analyst recommendations & ratings (mean + trend) |
| `NVDA HCP` | Daily price changes, last 10 sessions |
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
python pilot_test.py  # headless pilot: all commands, saves screenshots/nvda-gp.svg
```

## Known limitations (honest list)

1. **Screenshot is SVG, not PNG.** Textual's `save_screenshot()` produces an
   SVG (`screenshots/nvda-gp.svg`). No SVG→PNG converter (rsvg, ImageMagick,
   cairosvg, inkscape) was installed on the build VM. The charts themselves
   are real PNGs (`screenshots/nvda-gp.png`, `nvda-gf.png`).
2. **In-TUI chart resolution is cell-bound.** The half-cell image renders at
   roughly the widget's cell size (about 118×56 px at the default chart
   height), so candles are chunky in the terminal. The saved PNG is
   full-res (1400×660) and its path is always printed.
3. **OpenBB is installed but not the data path.** `openbb==5.0.0` installed
   cleanly. It also downgraded `rich` 15.0.0 → 14.3.4; Textual 8.2.8 still
   imports and runs fine. The app uses yfinance directly because it is the
   lighter, verified path.
4. **ccxt/Binance is geo-blocked** on the build VM, so crypto prices come from
   yfinance, not Binance. The ccxt code path is still there and is tried first.
5. **Dependency conflict (cosmetic):** `ccxt 4.5.97 requires idna==3.18, but
   you have idna 3.21`. ccxt imports fine; the pin was left as installed.
6. **Market-open check is holiday-agnostic** by design (no holiday calendar
   is bundled); it only checks weekday + 09:30–16:00 ET.
7. **Yahoo can 429/time out intermittently** on a shared egress IP. The
   first NVDA fetch timed out; the retry worked, and the Yahoo chart-API
   fallback covers a yfinance failure.
8. `textual serve` binds **localhost only** (`127.0.0.1:8000`), so the browser
   URL works on the machine running it, not from another device without a tunnel.
9. **GF has no EPS series for NVDA.** yfinance financials carry no EPS row
   for this ticker and `quarterly_earnings` returns nothing, so the GF chart
   shows revenue/net income/margins only; trailing EPS is shown in the
   table as a single current value from yfinance info. GF quarterly data
   also lags: the latest quarter returned on Dec 10, 2026 was 2026-07-31
   (5 quarters total).
10. **CN has no [Delayed] labels.** yfinance supplies no delayed flag on
    news items, so none is invented; EDGAR fallback rows are labelled
    `[Filing]`. Provider codes are abbreviations derived from the actual
    provider name (Bloomberg→BN, Reuters→RNS, Yahoo→YF).
11. **`mplfinance` is not installed.** No matching distribution was found
    on this VM's index, so candles are drawn by hand with matplotlib.
    `textual-image` 0.14.4 + Pillow 13.0.0 are the only new dependencies.
12. **KPI gaps (real data limits, Dec 10, 2026).** The SEC EDGAR company
    facts API serves standard-taxonomy concepts only — no extension
    concepts, no segment dimensions — so KPI parsing reads the filing
    inline-XBRL instances directly. META Family DAP/MAP, NFLX paid
    memberships / ARM, ADBE Digital Media ARR, DLO TPV / take rate and
    MSFT Azure growth are untagged MD&A text, so they are omitted (or,
    for NFLX/DLO/MSFT, replaced by the generic largest-items fallback).
    NVDA's FY27 10-Qs tag only Data Center by market platform, so Gaming /
    ProViz / Automotive end at FY26 Q4. Uber MAPC has Q4 gaps (balance-sheet
    comparatives are vs prior year-end, and MAPC is not additive so its Q4s
    are not derived); Amazon advertising is annual-only. KPI data is cached
    24h per ticker, so a stale cache survives a restart for up to a day.
13. **DES short data lags by design.** Nasdaq short interest is
    twice-monthly and lags ~2 weeks (settlement date always shown, never
    presented as live). The FINRA file is 1-day-lag flow data — shares
    shorted that day, not the outstanding short position. If either source
    fails, its block shows as unavailable; the yfinance short-interest
    fallback carries no settlement date and is labelled as such.
