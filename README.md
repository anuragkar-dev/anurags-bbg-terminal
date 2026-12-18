# Qualterm

Qualterm makes investing simple. Get stock analysis, custom KPIs, valuation metrics, filings, and decades of price history in your terminal.

Black background, white primary text, yellow used sparingly for section
titles, the security-header price and the active tab, orange for news
headlines only, green for up, red for down, blue for the active tab and
links, thin dark-gray (`#333333`) borders. Command line pinned to the top,
status bar at the bottom with the clock and whether the US market is open
(NYSE hours 09:30-16:00 Mon-Fri US/Eastern, **holiday-agnostic** -
labelled as such in the status bar).

## How this was built

**This project was vibe-coded with Muse (Meta's personal AI agent).** It was
built from a single prompt, in one session on Dec 9, 2026, and then verified
with a headless test pilot that ran every command against live data. The full
original prompt is reproduced verbatim below, in the "Original prompt" section,
so you can see exactly what was asked for and judge the result against it.
The Dec 10 rebuilds below then added features beyond that prompt
(real charts, technicals, KPI, DES short blocks, pinned header).

**Dec 10, 2026 rebuild:** the all-amber look and the ASCII chart were
replaced. The palette is now Bloomberg-like (above), GP/GF render real
matplotlib charts, CN follows the Bloomberg CN screen layout, and GP
carries a technicals strip with only the indicators Anurag actually uses.
See "Charts" and "Technicals" below.

**Dec 10, 2026 v0.3.0:** new `KPI` command (company-specific
company-specific metrics from SEC EDGAR XBRL: Uber insurance reserves,
AWS, Reality Labs, Data Center revenue), DES rebuilt to the Bloomberg DES
screen with Nasdaq short interest + FINRA daily short volume, and a
pinned active-ticker header (price, $ and % change, refreshed every 5s)
that stays put across every command. See "KPI", "DES" and "Pinned
active-ticker header" below.

**v0.4.0 audit fixes:** a read-only audit of v0.3.0 found correctness
and honesty defects (backtest fills earning the overnight gap, XBRL
unit/dimension matching, failures cached for 24h, a hard-coded
personal contact email, a pilot test that asserted nothing, and
more). v0.4.0 fixes them: next-open backtest fills on Adj Close with
costs on both strategies, strict BT validation, ticker whitelist,
exact XBRL unit/dimension matching with amendments included,
partial-result cache TTL, generation-token command handling, a
WORLD panel that updates in place, unique chart filenames, runtime
dependencies trimmed to what the app imports, and deterministic
offline unit tests (`tests/`) that CI runs on every push. The live
pilot now asserts structural checks and exits non-zero on failure;
it runs manually/nightly, not in push CI. See CHANGELOG.md and
TEST_LOG.md. Backtest numbers published for v0.3.0 and earlier were
computed under the old fill economics and are superseded (see
"Backtest rules").

## Original prompt (verbatim, Dec 9, 2026, 23:01 EST)

> Build me a Bloomberg-style terminal in Python, senior engineer level. Clone OpenBB-finance/OpenBB and Textualize/textual, pip install openbb textual textual-dev vectorbt ccxt, pure black background, amber text #FFB000, monospace, thin amber borders, command line pinned top, status bar bottom with clock and US market open, panels WORLD refreshing 60s, CHART daily candles with 50/200-day averages, NEWS for active ticker, BACKTEST rule vs buy & hold with equity curve/CAGR/max drawdown/Sharpe, commands NVDA GP/DES/FA/CN, WEI, ECO, BT NVDA SMA 50 200, data free only stocks via OpenBB yfinance, macro FRED ask for key, filings SEC EDGAR, crypto Binance via ccxt, backtest 0.1% fees/slippage, fills next bar, hold out last 30% out-of-sample, launch, run NVDA GP, screenshot, full command list, run textual serve for browser.

## Files

| File | What it is |
|---|---|
| `main.py` | The whole app: UI (Textual), data layer, real charts, technicals, backtest |
| `pilot_test.py` | Headless Textual pilot (live data): runs every command, asserts structural checks, exits non-zero on failure; `--offline` runs the unit tests |
| `pyproject.toml` | Project metadata, pinned dependencies, ruff config, `qualterm` entry point  |
| `requirements.txt` | Runtime dependencies only, pinned (Python 3.12.3). Optional extras (`serve`, `research`) are in `pyproject.toml` |
| `tests/test_offline.py` | Deterministic offline unit tests (synthetic fixtures, no network); run by CI |
| `TEST_LOG.md` | What was tested, with real numbers and real failures |
| `screenshots/<ticker>-<kind>-<session>-<rand>.png` | Chart PNGs (GP/GF/KPI), full-res matplotlib renders. Filenames are unique per render so concurrent commands/sessions never overwrite each other; the exact path is printed in the TUI. Older fixed-name PNGs (`nvda-gp.png` etc.) in this repo are from pre-v0.4.0 runs |
| `screenshots/nvda-gp.svg` | NVDA GP screenshot from a pre-v0.4.0 pilot run (SVG, that is the format Textual produces) |
| `screenshots/pilot-*.txt` | Pilot log dumps. The pilot writes these to a temp dir by default (`--out-dir` / `PILOT_OUT_DIR` to override); they are gitignored so a run never overwrites tracked logs |
| `kpi_cache/` | Disk cache of resolved KPI data, one JSON file per ticker (generated at runtime, gitignored). Complete results cache 24h; partial/failed results cache only ~5 minutes and are labelled partial |
| `.env.example` | `FRED_API_KEY` and `SEC_CONTACT_EMAIL` placeholders, no real key or personal address is in this repo |
| `.github/workflows/ci.yml` | CI: ruff + offline unit tests on push/PR; live pilot manual/nightly only |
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
qualterm
```

Environment variables (see `.env.example`; export them in your shell
or copy `.env.example` to `.env`, `.env` and `.env.*` are
gitignored, `.env.example` is not):

- `SEC_CONTACT_EMAIL`, **set this to your own address.** It is sent
  in the User-Agent to SEC EDGAR (and FRED/FINRA). The built-in
  placeholder is `you@example.com`, which SEC may reject. No
  personal address is hard-coded in the app.
- `FRED_API_KEY`, optional; enables the ECO command.

Output directories: chart PNGs go to `screenshots/` and the KPI
cache to `kpi_cache/`, both **next to `main.py`** (not the current
working directory). Running from a clone, that is the repo root.
If you `pip install .`, they are created next to the installed
`main.py` (site-packages), which may be shared or read-only, running
from a clone is the supported layout.

## Open it in a browser

`textual-serve`/`textual-dev` are an optional extra, not a runtime
dependency:

```bash
.venv/bin/pip install ".[serve]"
.venv/bin/textual serve --port 8000 main.py
# then open http://localhost:8000
```

**Warning: never expose this beyond localhost.** `textual serve`
has no app-level authentication: anyone who can reach the served
port gets full command access, outbound fetches from your host
(including with your `FRED_API_KEY`) and file writes under
`screenshots/` and `kpi_cache/`. Do not bind it to a LAN/public
interface and do not tunnel it. (A serve process was running on the
build VM on Dec 9, 2026, bound to localhost; that was a one-off
check, not a currently running service.)

## Data, free only, and what path is actually used

| Source | Status at build time (Dec 9-10, 2026) |
|---|---|
| Stocks: yfinance direct | **Working.** NVDA 1y history (251 bars), last close $132.82 on 2026-12-09, +2.28%. One transient Yahoo timeout occurred on the first attempt, then it worked. |
| Stocks: OpenBB + yfinance provider | **Not used, and no longer a runtime dependency.** OpenBB was installed during the original build (see the verbatim prompt) but the app always used yfinance directly. OpenBB/scipy/numba/plotly/vectorbt now live in the optional `research` extra; nothing in `main.py` imports them. |
| Crypto: Binance via ccxt | **Blocked.** `api.binance.com` returns "Service unavailable from a restricted location". `fetch_world()` catches the failure and falls back to yfinance BTC-USD / ETH-USD, which work. |
| Macro: FRED | **Key optional.** `FRED_API_KEY` env var, not hardcoded. No key was set at build time, so ECO shows "FRED_API_KEY is not set" instead of inventing events. Set your own key (see `.env.example`) to enable it. |
| Filings: SEC EDGAR | **Working.** `data.sec.gov/submissions/CIK0001045810.json` returns NVIDIA CORP filings when the User-Agent carries a contact address. Set `SEC_CONTACT_EMAIL` to your own; the placeholder default (`you@example.com`) may be rejected. Used as the news fallback. |
| XBRL: SEC EDGAR company facts | **Working.** `data.sec.gov/api/xbrl/companyfacts/CIK.json` serves standard-taxonomy concepts only (no extension concepts, no segment dimensions). Used for Adobe RPO. |
| XBRL: SEC EDGAR filing instances | **Working.** Inline-XBRL 10-K/10-Q primary documents parsed with a stdlib regex parser (contexts, `ix:nonFraction` facts, segment dimensions). This is where extension concepts (Uber insurance reserves) and segment facts (AWS, Reality Labs, Data Center) live. Uber MAPC / Trips / Gross Bookings are not XBRL-tagged at all; they come from the MD&A key-metrics tables in the same filings. |
| Short interest: Nasdaq API | **Working.** `api.nasdaq.com/api/quote/{TICKER}/short-interest` (User-Agent Mozilla/5.0, Accept application/json). Twice-monthly settlements, lags ~2 weeks, never presented as live. yfinance `sharesShort` fields are the fallback only, labelled as such (no settlement date). |
| Short volume: FINRA daily file | **Working.** `cdn.finra.org/equity/regsho/daily/CNMSshvolYYYYMMDD.txt`, pipe-delimited. Latest file found by walking back up to 10 calendar days (long holiday + publication lag); a malformed matching row continues the walk to older files, and zero total volume renders the short % as n/a, not 0.0%. 1-day-lag flow data (shares shorted that day), not the outstanding position. |
| Stooq (price fallback) | **Blocked, not used.** Stooq answers with a JavaScript browser-verification challenge. The code instead falls back to Yahoo's chart API (`query2.finance.yahoo.com`), same data as yfinance. |

## Panels

- **WORLD**, S&P 500, Dow, Nasdaq, Russell 2000, ES/NQ futures, EUR/USD,
  GBP/USD, USD/JPY, US 10Y yield, BTC, ETH. A dedicated panel that
  updates in place every 60s (it does not append a new block to the
  log each refresh). Each row is single-source: crypto price and %
  change both come from ccxt/Binance (USDT, labelled as such) when
  it answers, otherwise both from yfinance (USD); ccxt failures back
  off instead of retrying every refresh. Values verified Dec 9-10,
  2026 are in TEST_LOG.md.
- **CHART (GP)**, a real matplotlib chart: green/red candles with wicks,
  volume bars, SMA20 (yellow) / SMA50 (blue) / SMA200 (orange) overlays,
  last 60 sessions (5 years fetched so the weekly MACD and 52-week
  high have real history). Rendered to a uniquely named PNG under
  `screenshots/` (exact path printed) and shown in the TUI with
  textual-image half-cells. There is no ASCII chart anywhere:
  if the image widget cannot render, the PNG path is printed instead.
- **FUNDAMENTALS (GF)**, same rendering path: quarterly revenue and net
  income bars, net/gross margin lines (and an EPS line when yfinance
  supplies an EPS series), plus a table of the latest period's values.
  Falls back to annual data when quarterly is unavailable.
- **NEWS (CN)**, Bloomberg CN layout: security header (ticker, exchange,
  last price in yellow, change in green/red, volume, open/high/low, time),
  tabs row (Search News active, Actions, Custom Searches, Translate,
  Key Themes), "Top Ranked News" (numbered, Yahoo's relevance order) and
  "Time Ordered News" (newest first). Headlines in orange, source code and
  time in white right-aligned columns. "Suggested Functions" footer points
  to `ANR` and `HCP`, which are real commands. Data is yfinance headlines;
  if yfinance returns none, the latest SEC EDGAR filings for that ticker,
  labelled `[Filing]` with date-only stamps (no invented times). Headlines are never fabricated; provider codes are abbreviations of the actual provider name. NVDA returned 10 real headlines on
  Dec 10, 2026, e.g. "Nvidia CEO Huang lays out sweeping export controls
  in statement to House Intelligence Committee".
- **KPI**, company-specific company-specific metrics: the
  operating numbers generic financials miss, one small chart per metric
  (max 6), each titled with its latest value + YoY change, plus a compact
  latest-values table. Quarterly where available, else annual. Data is SEC
  EDGAR XBRL (filing instances for extension concepts and segment facts,
  company facts API for Adobe RPO, MD&A tables for Uber's untagged
  metrics). Values come from those sources or are derived by stated
  arithmetic (Q4 = FY − 9M, take rate = quarterly revenue / quarterly
  gross bookings, insurance reserves = current + non-current); a KPI
  with no usable data is listed under "Omitted", not guessed or
  substituted with a different metric. Complete results cache on
  disk for 24h per ticker (`kpi_cache/<TICKER>.json`); a partial
  fetch (some filings failed) is labelled partial and cached only
  ~5 minutes, so a transient EDGAR failure cannot present degraded
  data as current for a day. See the curated KPI map below.
- **KPI Fundamentals/Metrics tabs** , Qualterm chart cards (3×4 grid, each card titled with
  its latest value + change): drawdown from all-time high (full price
  history, split-adjusted close), historical trailing P/E with the
  current forward P/E as a marker at the latest date only (forward
  history has no free source, so no historical forward series is
  drawn), P/S, P/B, EV/EBITDA, quarterly revenue / EPS / FCF bars
  with YoY labels, gross/operating/net margin lines, diluted share
  count (split-adjusted), dividend yield history, and book /
  tangible book value per share. Adj FCF (quarterly card and Adj
  FCF yield) is OCF minus capex minus SBC; for UBER it also
  deducts the insurance reserve build
  (`uber:IncreaseDecreaseInInsuranceReserve`, read from filing
  XBRL because company facts does not serve extension concepts),
  and quarters without every required tag are omitted rather than
  shown partly adjusted. The NOW KPI pack includes SBC % of
  revenue: SBC expense allocated by function (dimensioned
  `ShareBasedCompensation` filing facts, summed) over quarterly
  revenue. The cash-flow SBC addback runs lower (Q1 2026: $547M
  addback vs $558M expense) and is the separate Stock-based
  compensation series. Bank-like issuers (classified by
  SIC where available, else the no-gross-profit/operating-income
  heuristic, labelled as such) replace EV/EBITDA with ROE (TTM) and
  omit the FCF card, neither is meaningful on a bank balance sheet.
  Price is yfinance; fundamentals are SEC EDGAR company facts XBRL
  in each concept's expected unit (USD, USD/shares for EPS, shares
  for counts, a concept tagged only in another unit yields no
  series). Quarterly flow values are reported or derived from
  cumulative YTD chains (Q4 = FY − 9M); EPS and share counts are
  never derived by differencing. Valuation history aligns month-end
  price with fundamentals by **filing date** (a quarter counts only
  once first filed, the earliest filing for that period, not the
  comparative re-filing a year later, and inputs older than ~200
  days are dropped), and uses
  diluted weighted-average shares, so P/S, P/B and EV are
  approximations, labelled in the output table. A chart with no
  reliable data is omitted and listed, not filled with a substitute.
  Complete fundamentals cache 24h per ticker
  (`kpi_cache/<TICKER>-fc.json`), partial results ~5 minutes; price
  is refetched every run.
- **DES**, Bloomberg DES screen: security header (same as CN), company
  description paragraph, Company Information (address, phone, website,
  employees, sector, industry, country, fiscal year end from SEC
  submissions), Market Data (market cap, shares outstanding, float, 52-week
  high/low, beta, dividend yield, trailing/forward P/E, average volume),
  Short Interest (Nasdaq: shares short, % of float, days to cover, prior
  settlement + change, settlement date shown; yfinance fallback labelled
  with date unknown), Short Volume (FINRA daily file: short volume, short
  exempt volume, total volume, short % of volume, file date shown), and a
  Suggested Functions footer (GP, GF, KPI, FA, CN, ANR, HCP). The
  short blocks render even when yfinance company info is empty. A
  failed short-data source renders its block as unavailable, never
  a stale number; % of float divides settlement-date interest by
  current yfinance float and is labelled mixed-dates.

## Pinned active-ticker header

Once any ticker command has run (`NVDA GP`, `UBER KPI`, ...), a one-line
header pins to the top of the screen under the command line: ticker in
bold yellow, price in yellow, $ and % change in green/red, same palette
as the CN security header. It refreshes every 5 seconds via
`set_interval(5, ...)` calling the same yfinance quote fetch CN uses,
updating only the header widget, the screen is never re-rendered and
scroll/command state is never reset. Switching commands (GP → DES → CN →
FA → KPI) never replaces or scrolls it away; only the panel below changes.
A command for a different ticker switches the header to that ticker.
Non-ticker commands (WEI, ECO, HELP, BT) leave it as-is. If a refresh
fetch fails (network, Yahoo 429), the last good price stays on screen
with a `[stale <age>s]` marker; if no fetch has ever succeeded it
shows `unavailable (retrying every 5s)` rather than `loading...`
forever. A price is never invented, a superseded command's output
never overwrites a newer command's screen (generation token), and
fetch failures surface as an in-TUI error line instead of a crash.

## Curated KPI map

Each entry maps a display name to the XBRL concept(s) / MD&A table to
look up, verified against the live SEC EDGAR data on Dec 10, 2026. A
concept that does not exist for that company is omitted, not substituted.

| Ticker | KPIs (as implemented) |
|---|---|
| UBER | Insurance reserves (current + non-current, `uber:InsuranceReserveCurrent` + `uber:InsuranceReserveNoncurrent`, summed), Gross bookings, Trips, Monthly active platform consumers, Take rate (revenue / gross bookings, computed only from real values). Gross bookings / Trips / MAPC are not XBRL-tagged; they come from the MD&A key-metrics tables (10-Q) and the 10-K quarterly segment table (Mobility + Delivery + Freight). Q4 Trips derived as annual Trips minus Q1-Q3 (annual = sum of quarters). |
| AMZN | AWS net sales, AWS operating income, Advertising services revenue, Online stores revenue, Third-party seller services revenue, Subscription services revenue (segment-dimension facts in 10-K/10-Q). Advertising is annual-only: Amazon's 10-Qs do not tag it quarterly. |
| META | Family of Apps revenue, Family of Apps operating income, Reality Labs revenue, Reality Labs operating loss. Family DAP / MAP are not XBRL-tagged (MD&A text only) and are omitted. |
| NVDA | Data Center revenue, Data Center: Hyperscale, Data Center: AI Clouds, Industrial & Enterprise, Edge Computing revenue. NVDA changed its revenue-by-market-platform presentation in FY27 Q1 (period ended 2026-04-26), recasting comparatives; Gaming / Professional Visualization / Automotive members no longer appear in current filings, so those series were replaced rather than left frozen at FY26 Q4. |
| AVGO | Semiconductor Solutions revenue + operating income, Infrastructure Software revenue + operating income. |
| GOOG | YouTube advertising revenue, Google Cloud revenue. |
| ADBE | Remaining performance obligations (company facts API), Digital Media segment revenue. Digital Media ARR is not XBRL-tagged and is omitted. |
| NFLX / DLO / MSFT / any other ticker | No usable curated XBRL KPI (paid memberships, ARM, TPV, Azure growth are untagged MD&A text). Generic fallback: the largest income-statement + balance-sheet items by absolute value from yfinance financials, labelled as such. |

Rules that apply to every series: a fact must match the expected
unit exactly and, for a segment KPI, carry exactly that one segment
member (typed-member dimensions count as dimensions, so a subtotal
cannot pass as the consolidated figure; substring member matches do
not qualify). Filings are read newest-first including amendments
(10-K/A, 10-Q/A, 20-F/A), so a restatement wins over the original.
Quarterly Q4 is derived as full-year minus 9M only when both share
the fiscal-year start; sign-flip Q4s (profitable year, loss Q4) are
accepted and the derived point is labelled. Uber's take rate uses
quarterly revenue only, an annual revenue series is never divided
by quarterly gross bookings. YoY is matched by date (~12 months
earlier, within 14 days), not by index, because some series have Q4
gaps, and is reported n/a when the base value is zero or negative
(a loss narrowing from −4 to −2 is not "−50% YoY"). Points are
labelled by period-end date, not calendar quarter, so fiscal
quarters (NVDA/AVGO/ADBE) are not misidentified. A curated concept
that does not exist for a company is omitted; the generic fallback
(only when no curated series resolves at all) is labelled as
yfinance largest-items.
- **BACKTEST**, SMA crossover vs buy & hold: CAGR, max drawdown,
  Sharpe and total return for in-sample and out-of-sample, printed
  as metrics (the equity series is computed internally but not
  charted or printed). Engine is plain pandas with next-open fills
  (see "Backtest rules"); vectorbt is not used and is not a runtime
  dependency.

## Charts, how GP/GF render, and why

Textual 8.2.8 has no image widget, so charts are drawn with matplotlib
(candles drawn by hand, `mplfinance` has no installable distribution on
this VM) and displayed with `textual-image` 0.14.4. On a real terminal
that reports Sixel or Kitty-graphics (TGP) support in textual-image's
probe, the auto `Image` widget shows the full-resolution PNG. Everywhere
else, plain terminals, `textual serve` in the browser, the headless
pilot, it uses `HalfcellImage`: the auto widget falls back to unicode
rendering when stdout is not a TTY, and unicode blocks as a graph is
what the user rejected. `BBG_CHART_IMAGE=halfcell|auto` forces a mode.

Half-cell resolution is cell-bound (roughly one pixel per column, two
per row), so text baked into a full-res PNG is crushed to illegibility
in the panel. Two fixes (Dec 17, 2026): (1) a native Textual caption
above the chart carries the title, legend and key values in sharp text
(KPI captions name every panel/card in order with latest values);
(2) half-cell mode displays a dedicated TUI render (`*-tui.png`) with
much larger relative axis fonts and thicker lines for GP/GF, and no
baked text at all for the multi-panel KPI grids, where no font size
survives the downscale. The full-res PNG is always saved and its path
printed. Chart panel height adapts per command (GP/GF 32 rows, KPI by
panel rows capped so the log stays visible). One persistent
image widget is reused across chart calls: removing and remounting it
left the pilot's idle-wait timing out (see TEST_LOG.md).

## Technicals, only what Anurag uses

GP prints a color-coded strip under the chart. Every line carries a
one-line why it matters. No indicator is added for decoration.

| Indicator | Why it matters |
|---|---|
| SMA 20/50/200 + price vs each | The trend filter for every trade idea |
| 50 vs 200 (golden/death cross) | Long-trend regime; the cross event is shown only if the flip happened within the last 20 sessions |
| Distance from SMA200 | How stretched price is vs the long trend |
| RSI-14 | Momentum gauge; <30 oversold, >70 overbought (amber at extremes) |
| MACD daily | Daily momentum; histogram >0 means momentum is building |
| MACD weekly | Weekly trend check on completed Friday weeks only (the in-progress week is excluded and labelled; needs ≥104 weekly bars from the 5y fetch): daily signals only count if weekly agrees |
| Bollinger %B + distance to lower band | %B near 0 = price riding the lower band, stretched down (population std, ddof=0, the platform convention) |
| Williams %R / CCI | Shown only as oversold context (%R < -80, CCI < -100) |
| Distance from 52-week high | Drawdown from the intraday high over the last 252 bars (labelled by actual bar count when history is shorter; green within 10%): how much has already been given back |
| 1M / 3M returns | Short-term momentum: is the tape turning, or just bouncing |
| Relative volume | Participation: a move on >1.5x volume is real, on thin volume it is noise |
| ATR(14) as % of price | Expected daily swing: size the position off this |

Colors: green = above SMA / positive / golden cross, red = below SMA /
negative / death cross, amber = RSI extremes, Bollinger %B / Williams
%R / CCI oversold extremes, and volume spikes. The cross event is
shown only when the flip is inside the last 20 sessions (flip day
plus today), and "today" is worded as such.

## Backtest rules (exact)

- Signal from close t (SMA fast vs slow on Close), **fill at open
  t+1**: the overnight gap from the signal close to the fill open is
  never earned, on entries or exits. If opens are unavailable the
  fill falls back to close t+1 (also gap-excluding). The fill model
  used is printed in the output (`fill` field).
- Returns use **Adj Close** when available (dividends credited,
  opens scaled by the Adj/Close factor), else Close with dividends
  excluded; the series used is printed (`price_series`).
- Costs: 0.1% fees **and** 0.1% slippage **per side** (0.2% per
  position change, **0.4% round trip**), charged to the rule and to
  buy & hold alike (entry plus a forced final liquidation for both).
- The SMA warmup (first `slow` bars) is excluded from both curves
  and from the CAGR clock; the actual evaluated span is reported
  (`actual_years`, evaluated bars), a short history is never
  labelled "10y".
- Last **30%** of the evaluated period is out-of-sample, rebased on
  the bar before the split so the boundary return and any boundary
  trade cost are counted. In-sample and out-of-sample are reported
  separately, rule vs buy & hold. Nothing is fitted on the
  out-of-sample segment.
- "Trades" counts position changes (entries + exits, excluding the
  forced final liquidation); entries are reported separately
  (`n_entries`). The definition is printed with the result.
- Arguments are strict: exactly `BT <TICKER> SMA <fast> <slow>` with
  `1 <= fast < slow` and a whitelisted ticker; anything else is a
  usage error, never a silent 50/200 run.

**Superseded numbers:** the verified-run table published here for
v0.3.0 (`BT NVDA SMA 50 200`, in-sample rule +44.85% CAGR etc.) was
computed under the old semantics, fills that earned the overnight
gap, unadjusted closes, buy & hold paying no costs, warmup counted
in the clock, and the OOS boundary return dropped. Those numbers do
not describe the v0.4.0 engine and have been removed rather than
relabelled. Re-run `BT NVDA SMA 50 200` for current figures; the
output prints the fill model, price series, actual span and trades
definition alongside the metrics.

## Full command list

Commands are case-insensitive. Type in the top command line, Enter to run.

| Command | What it does |
|---|---|
| `NVDA GP` | Price chart, real candles + volume + SMA20/50/200 + technicals strip (any ticker works: `AAPL GP`) |
| `NVDA GF` | Fundamentals graph, revenue / net income / EPS / margins + latest values table |
| `NVDA KPI` | KPI screen, Fundamentals tab: revenue/EPS/FCF bars, margins, shares, dividend yield, book value, plus money KPIs. `NVDA KPI METRICS` for Metrics tab: drawdown, P/E, P/S, P/B, EV/EBITDA, plus count/pct KPIs. SEC EDGAR XBRL + MD&A |
| `NVDA DES` | Bloomberg DES screen, description, company information, market data, Nasdaq short interest + FINRA daily short volume |
| `NVDA FA` | Financials, annual income statement, balance sheet, cash flow |
| `NVDA CN` | Company news, Bloomberg CN layout (see Panels) |
| `NVDA ANR` | Analyst recommendations & ratings (mean + trend) |
| `NVDA HCP` | Daily price changes, last 10 sessions |
| `WEI` | World equity indices (same as the WORLD panel) |
| `WORLD` | World panel, indices, futures, FX, 10y yield, BTC, ETH (60s refresh) |
| `ECO` | Economic calendar, FRED releases/dates; needs `FRED_API_KEY`, otherwise states that plainly and shows no invented events |
| `BT NVDA SMA 50 200` | Backtest SMA crossover, requested 10y with actual span reported (next-open fills, Adj Close, 0.2%/side costs both strategies, last 30% OOS, rules above). Any whitelisted ticker and any `1 <= fast < slow` pair: `BT AAPL SMA 20 50` |
| `HELP` | This command list, in the terminal |
| `Q` / `QUIT` | Exit the terminal |

Default ticker is NVDA. If you type just a ticker (`NVDA`), it runs `GP`.

## Development

```bash
ruff check .        # lint (line length 100, see pyproject.toml)
ruff format .       # format
python -m unittest discover -s tests -v   # offline tests, no network
python pilot_test.py --offline            # same, via the pilot entry point
python pilot_test.py                      # live pilot: all commands vs live
                                          # data, asserts, non-zero on failure;
                                          # logs to a temp dir (--out-dir DIR
                                          # or PILOT_OUT_DIR to override)
```

CI (`.github/workflows/ci.yml`) runs ruff (pinned `ruff==0.14.2`,
matching `.pre-commit-config.yaml`) and the offline tests on
push/PR with `permissions: contents: read` and job timeouts. The
live pilot runs only on manual dispatch or the nightly schedule -
against Yahoo/SEC/Nasdaq/FINRA from a shared runner IP it would be
flaky by design in push CI. Action references are version tags
(`actions/checkout@v4`, `actions/setup-python@v5`,
`actions/upload-artifact@v4`), not commit SHAs.

## Known limitations (honest list)

1. **Screenshot is SVG, not PNG.** Textual's `save_screenshot()` produces an
   SVG. No SVG→PNG converter (rsvg, ImageMagick, cairosvg, inkscape)
   was installed on the build VM. The charts themselves are real
   PNGs under `screenshots/` with unique per-render filenames.
2. **In-TUI chart resolution is cell-bound on half-cells** (browser serve
   and plain terminals): shapes are chunky and KPI panels carry no
   baked text, the native caption above the chart names panels in
   order with values, and the saved PNG is full-res with its path
   printed. A Sixel/TGP terminal shows the full-res PNG directly.
3. **OpenBB is not the data path and not a runtime dependency.** It was
   installed during the original build (`openbb==5.0.0`, which
   downgraded `rich` 15.0.0 → 14.3.4) but the app uses yfinance
   directly. Since v0.4.0 OpenBB/scipy/numba/plotly/vectorbt are
   only in the optional `research` extra and `textual-serve`/
   `textual-dev` only in the `serve` extra.
4. **ccxt/Binance is geo-blocked** on the build VM, so crypto prices come from
   yfinance, not Binance. The ccxt code path is still there and is tried first.
5. **idna comes from ccxt:** `ccxt 4.5.97` declares `idna==3.18`, so
   idna is not pinned directly in `requirements.txt`/`pyproject.toml`;
   pinning a different idna makes a fresh install unresolvable.
   `tzdata` is pinned so `ZoneInfo("America/New_York")` works on
   platforms without system tzdata.
6. **Market-open check is holiday-agnostic** by design (no holiday calendar
   is bundled); it only checks weekday + 09:30-16:00 ET.
7. **Yahoo can 429/time out intermittently** on a shared egress IP. The
   first NVDA fetch timed out; the retry worked, and the Yahoo chart-API
   fallback covers a yfinance failure.
8. **`textual serve` has no authentication.** It is an optional extra;
   never bind it beyond localhost or tunnel it, anyone who can
   reach the port gets full command access (see "Open it in a
   browser").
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
    facts API serves standard-taxonomy concepts only, no extension
    concepts, no segment dimensions, so KPI parsing reads the filing
    inline-XBRL instances directly. META Family DAP/MAP, NFLX paid
    memberships / ARM, ADBE Digital Media ARR, DLO TPV / take rate and
    MSFT Azure growth are untagged MD&A text, so they are omitted (or,
    for NFLX/DLO/MSFT, replaced by the generic largest-items fallback).
    NVDA changed its market-platform presentation in FY27 Q1 to Data
    Center (Hyperscale + AI Clouds, Industrial & Enterprise) and Edge
    Computing, recasting comparatives; the KPI map follows the current
    exact member names. Uber MAPC has Q4 gaps (balance-sheet
    comparatives are vs prior year-end, and MAPC is not additive so its Q4s
    are not derived); Amazon advertising is annual-only. Complete KPI
    data is cached 24h per ticker, so a complete cache survives a restart
    for up to a day; partial results cache only ~5 minutes and are
    labelled partial in the output.
13. **DES short data lags by design.** Nasdaq short interest is
    twice-monthly and lags ~2 weeks (settlement date always shown, never
    presented as live); % of float uses current yfinance float and is
    labelled mixed-dates. The FINRA file is 1-day-lag flow data, shares
    shorted that day, not the outstanding short position. If either source
    fails, its block shows as unavailable (the blocks render even when
    yfinance company info is empty); the yfinance short-interest
    fallback carries no settlement date and is labelled as such.
14. **Git history was not examined by the v0.4.0 audit** (the audited
    copy was not a git repository), so whether the previously
    hard-coded contact email or any secret ever entered history is
    unanswered, not cleared. The current tree contains neither.
15. **Backtest equity curve is not displayed.** The engine computes
    rule/buy-&-hold equity series, but BT prints metrics only.
