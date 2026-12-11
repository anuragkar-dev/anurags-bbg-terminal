# TEST LOG — Bloomberg-style terminal

Build date: Dec 10, 2026 (VM time ~04:00–04:20 UTC; Dec 9, 23:00–23:20 EST).
Rebuild date: Dec 10, 2026, ~19:30–20:00 UTC (14:30–15:00 EST).
v0.3.0 date: Dec 10, 2026, ~20:00–20:45 UTC (15:00–15:45 EST).
All prices below are live fetches from that run, not hardcoded values.

## v0.3.0 (Dec 10, 2026) — KPI, DES rebuild, pinned header

What changed: new `KPI` command (Qualtrim / Fiscal.ai-style
company-specific metrics from SEC EDGAR XBRL, one small chart per metric,
max 6), DES rebuilt to the Bloomberg DES screen with Nasdaq short interest
+ FINRA daily short volume, pinned active-ticker header (price, $ and %
change, 5s refresh). No new dependencies (stdlib regex/urllib only); KPI
data cached 24h per ticker in `kpi_cache/`.

### KPI data-layer verification (live SEC EDGAR, Dec 10, 2026)

- The company facts API (`data.sec.gov/api/xbrl/companyfacts/CIK.json`)
  serves standard-taxonomy concepts only: 0 occurrences of segment member
  strings in companyfacts for NVDA/AMZN/META/GOOG/AVGO/ADBE; `uber:`
  concepts return HTTP 404 on the companyconcept endpoint; no
  `InsuranceReserveCurrent` in companyfacts. KPI parsing therefore reads
  the filing inline-XBRL instances (10-K/10-Q primary .htm) directly with
  a stdlib regex parser (contexts, `ix:nonFraction` facts, segment
  dimensions).
- **UBER KPI — all 5 render, 0 omitted.** Insurance reserves 9 pts,
  latest 2026-09-30 $13.709B (current $4.220B + non-current $9.489B, Q3
  2026 10-Q filed Nov 4, 2026); Gross bookings 12 pts, latest $59.819B;
  Trips 11 pts, latest 4.061B (Q4s derived as annual minus Q1–Q3:
  2024-12-31 3,068M = 11,273 − (2,572+2,765+2,868); 2025-12-31 3,751M);
  MAPC 9 pts, latest 215M (Q4 gaps: MAPC is a monthly average, not
  additive, so its Q4s are not derived); Take rate 11 pts, latest 24.7%
  (14,766/59,819), YoY −8.8%.
- **NVDA KPI — 4 render, 0 omitted.** Data Center 11 pts, latest
  2026-10-25 $107.610B (Q3 FY27; quarterly values reconcile exactly to
  the FY26 annual $193.737B); Gaming 8 pts, latest 2026-01-25 $3.727B;
  Professional Visualization 8 pts, latest $1.321B; Automotive 8 pts,
  latest $604M. NVDA's FY27 10-Qs tag only Data Center by market platform
  (verified: 0 GamingMember facts in the Q3 FY27 10-Q instance), so the
  other platforms end at FY26 Q4.
- **AMZN KPI — 6 render, 0 omitted.** AWS net sales 11 pts quarterly,
  latest 2026-09-30 $45.984B; AWS operating income 11 pts, $17.773B;
  Advertising services revenue 4 pts ANNUAL, latest 2025-12-31 $68.635B
  (Amazon's 10-Qs do not tag it quarterly); Online stores 11 pts,
  $68.470B; Third-party seller services 11 pts, $46.492B; Subscription
  services 11 pts, $14.006B.
- **META KPI — 4 render, 0 omitted.** Family of Apps revenue 11 pts,
  latest 2026-09-30 $64.158B; FoA operating income 11 pts, $17.117B;
  Reality Labs revenue 11 pts, $443M; Reality Labs operating loss 11 pts,
  −$4.129B.
- **GOOG KPI — 2 render, 0 omitted.** YouTube advertising revenue 11 pts,
  latest 2026-09-30 $11.207B; Google Cloud revenue 11 pts, $30.709B.
- **ADBE KPI — 2 render, 0 omitted.** Remaining performance obligations
  12 pts quarterly, latest 2026-08-28 $22.16B (company facts API);
  Digital Media segment revenue 8 pts quarterly, latest 2025-11-28
  $4.618B.
- **Generic fallback (no curated XBRL KPI):** NFLX renders Operating
  Revenue $45.183B FY25, Total Expenses, Normalized EBITDA, Total Assets,
  Total Non Current Assets, Retained Earnings; DLO renders Operating
  Revenue $1.055B FY25, Total Expenses, Total Assets $1.541B, Current
  Assets, Total Liabilities; MSFT renders Operating Revenue $331.839B
  FY26, Gross Profit, Normalized EBITDA, Invested Capital, Total
  Capitalization, Common Stock Equity. All labelled as yfinance
  largest-items fallback.
- **Omitted with reasons (untagged MD&A text, no XBRL fact):** META Family
  DAP/MAP, NFLX paid memberships / ARM, ADBE Digital Media ARR, DLO TPV /
  take rate, MSFT Azure growth. DLO CIK is 1846832 (dLocal Ltd), not
  1841558.

### KPI chart verification (opened the PNGs, not just checked they exist)

- `screenshots/uber-kpi.png` (119,857 bytes): 5 real charts — Insurance
  reserves $13.71B (+15.4% YoY), Gross bookings $59.82B (+20.3% YoY),
  Trips 4.06B (+15.6% YoY), MAPC 215.0M (+13.8% YoY), Take rate 24.7%
  (−8.8% YoY). Y-axes in $B / $M / %, grid, black background. **Pass.**
- `screenshots/nvda-kpi.png` (94,040 bytes): 4 charts. **Pass.**
- `screenshots/amzn-kpi.png` (162,608 bytes): 6 charts. **Pass.**
- In-TUI rendering: pilot mounts the same persistent `#chart_img` widget
  with the image set for all three KPI commands. **Pass.**

### Bugs found and fixed during KPI testing

1. Concept names passed without the taxonomy prefix
   (`InsuranceReserveCurrent` vs `uber:InsuranceReserveCurrent`) → the
   insurance-reserves and take-rate series came back empty. Fixed by
   joining `taxonomy:concept` when resolving the map.
2. Y-axis formatter late-binding closure: the `FuncFormatter` lambda
   captured the loop variable, so every axis was formatted with the last
   series' fmt — money axes showed `1400000000.0%`. Fixed by binding the
   fmt as a default argument.
3. YoY computed by index (`pts[-5]`) mislabelled a 5-quarter change as
   YoY for series with Q4 gaps (MAPC showed +19.4% instead of +13.8%).
   Fixed to date-matched YoY (point ~365 days earlier, within 14 days).
4. Q4 derivation required `q4 > 0`, rejecting loss series (META Reality
   Labs operating loss stuck at 9 pts, Q4s missing). Fixed to
   sign-consistency with the annual value; RL operating loss now 11 pts.
5. Generic fallback picked duplicate yfinance rows and share-count rows
   for DLO (two depreciation rows, "Treasury Shares Number"). Fixed with
   normalized-label dedupe, a denylist (`treasury`, `shares`), and a
   ≥4-points requirement.

### DES verification (NVDA, Dec 10, 2026)

- Nasdaq short interest API: settlement 11/30/2026, interest 333,748,482,
  avg daily volume 397,322,858, days to cover 1.0; prior 11/13/2026
  interest 305,326,286. Pilot DES shows 333,748,482, 1.44% of float,
  settlement 11/30/2026. **Pass.**
- FINRA daily short volume file (Dec 9, 2026): NVDA short 24,298,350.72 /
  total 107,722,646.60 = 22.6%; pilot DES shows 22.6% with the file date.
  Same file also verified UBER 44.9%, META 50.9%, AMZN 35.7%. **Pass.**
- Fiscal year end from SEC submissions: NVDA January 31, AMZN
  December 31. **Pass.**

### Pinned header verification

- After `NVDA GP`: header ` NVDA 126.08  -6.74 (-5.07%)`, 5s timer
  registered, quote populated. After `NVDA DES`: header still NVDA,
  ` NVDA 126.10  -6.72 (-5.06%)` (price updated by the 5s tick).
  After `HELP`: header still NVDA. **Pass.**
- 12 consecutive 5s-interval `_quote('NVDA')` fetches: 0 failures — no
  Yahoo throttling at this polling rate.
- Pilot bug (not an app bug): the HELP `$`/`%` check regex was written
  with double backslashes inside a raw string (`r'\\d'`), which can never
  match; the header text itself was correct (focused re-test after HELP:
  ` NVDA 126.46  -6.36 (-4.79%)`, quote populated, stale False). Regex
  fixed to single backslashes and the full pilot re-run: exit 0, HELP
  header `$`/`%` check True.

### Headless TUI pilot, v0.3.0 (`pilot_test.py`, Textual run_test, 120x40)

Exit code 0. All 14 commands typed into the real command line and
executed. Full log text per command is in `screenshots/pilot-*.txt`.
This is the final re-run after the pilot regex fix (see "Pinned header
verification"); the first run passed identically except for that one
buggy check.

| Command | Result |
|---|---|
| `NVDA GP` | **Pass.** GP PNG saved (53,968 bytes), chart widget mounted with image set, header timer registered, header ticker NVDA, header quote populated, header text ` NVDA 126.46  -6.37 (-4.79%)`. |
| `NVDA DES` | **Pass.** Header still NVDA after DES (` NVDA 126.46  -6.36 (-4.79%)`); short interest 333,748,482, settlement 11/30/2026, 1.44% of float, SHORT VOLUME block, 22.6% of volume. |
| `UBER KPI` | **Pass.** UBER KPI PNG saved (119,857 bytes), insurance reserves chart with $13.71B latest, gross bookings, take rate, no omissions, chart widget mounted. |
| `NVDA KPI` | **Pass.** NVDA KPI PNG saved (94,040 bytes), Data Center + Gaming charts. |
| `AMZN KPI` | **Pass.** AMZN KPI PNG saved (162,608 bytes), AWS net sales + advertising charts. |
| `NVDA GF` | **Pass.** GF PNG saved (47,187 bytes), chart widget mounted. |
| `NVDA FA` | **Pass.** Financials tables rendered (31,205 chars of log text). |
| `NVDA CN` | **Pass.** News rendered (35,189 chars). |
| `NVDA ANR` | **Pass.** (35,613 chars). |
| `NVDA HCP` | **Pass.** (36,171 chars). |
| `WEI` | **Pass.** (36,291 chars). |
| `ECO` | **Pass.** "FRED_API_KEY is not set" (36,488 chars). |
| `BT NVDA SMA 50 200` | **Pass.** (37,053 chars). |
| `HELP` | **Pass.** Header still NVDA after HELP, header has `$` and `%` change: True. |

### `textual serve` (browser), v0.3.0

- Command: `.venv/bin/textual serve --port 8000 main.py`.
- Verified: `curl http://127.0.0.1:8000/` → **HTTP 200** (Dec 10, 2026,
  after the v0.3.0 changes).

### Ruff, v0.3.0

- `ruff format main.py pilot_test.py` + `ruff check main.py pilot_test.py`
  clean; `ruff format --check` clean.

## Rebuild (Dec 10, 2026) — Bloomberg-look, real charts

What changed: palette (black/white/yellow/orange/green/red/blue, gray
borders — no more all-amber), GP/GF now render real matplotlib charts
shown via textual-image half-cells, CN redesigned to the Bloomberg CN
layout, new GF/ANR/HCP commands, GP technicals strip. Backtest engine
untouched.

### New installs

| Package | Version | Notes |
|---|---|---|
| textual-image | 0.14.4 | `HalfcellImage` widget; Pillow 13.0.0 pulled in as its dependency |
| Pillow | 13.0.0 | required by textual-image |

`mplfinance` was NOT installed: `pip index versions mplfinance` returned
"No matching distribution found" on this VM, so candles are drawn by hand
with matplotlib (rectangles + wicks). Verified visually — see below.

### Image-rendering path (why half-cells)

textual-image's auto `Image` widget picks TGP/Sixel when a TTY supports
it, half-cells on a plain TTY, and **unicode** when stdout is not a TTY —
which is exactly the case under `textual serve` and in the headless pilot.
Unicode blocks as a graph is what the user rejected, so the app uses
`HalfcellImage` explicitly: colored half-block characters, which render in
any terminal and in the browser. The full-res PNG (1400x660) is always
saved and its path printed.

### Chart verification (opened the PNGs, not just checked they exist)

- `screenshots/nvda-gp.png` (53,970 bytes): real green/red candles with
  wicks, volume bars, SMA20 yellow / SMA50 blue / SMA200 orange, grid,
  black background. Last 60 sessions, NVDA 09/17–12/10/2026. **Pass.**
- `screenshots/nvda-gf.png` (47,187 bytes): quarterly revenue (blue) and
  net income (green) bars, net margin (white) + gross margin (orange)
  lines, last 5 quarters (2025-07 to 2026-07 — that is all yfinance
  returns). **Pass.**
- In-TUI rendering verified via the pilot SVG (`screenshots/nvda-gp.svg`,
  765,744 bytes): 3,068 half-cell `▀` characters and 3,198 fill attributes
  in the SVG, i.e. the chart image is actually displayed inside the TUI,
  not just saved to disk.

### Technicals verification (NVDA, Dec 10, 2026, live data)

- SMA 20/50/200: 147.69 / 186.92 / 200.53 — price below all three.
- 50 vs 200: **death cross 9 sessions ago (2026-11-27)** — correctly
  detected as a flip within the last 20 sessions.
- Distance to SMA200: -36.9%. RSI(14): 31.4 (neutral).
  MACD daily -15.11 / sig -14.76 (hist -0.35); MACD weekly -16.99 / sig
  -6.04 (hist -10.95). Bollinger %B 0.08 (+3.4% vs lower band).
  Williams %R -96 and CCI -134 both shown (oversold context, both
  triggered). 52w high: -47.1% vs 239.24. 1M/3M: -25.1% / -42.0%.
  Rel volume 0.5x. ATR(14) 8.3% of price.
- All values cross-checked against the same live yfinance closes used for
  the chart; the death-cross date matches the SMA50/SMA200 crossover in
  the data.

### Headless TUI pilot, rebuild (`pilot_test.py`, Textual run_test, 120x40)

Exit code 0. All 11 commands typed into the real command line and executed.
Full log text per command is in `screenshots/pilot-*.txt`.

| Command | Result |
|---|---|
| `NVDA GP` | **Pass.** Real chart PNG saved (53,970 bytes), chart widget mounted with image set, header + full technicals strip in log. |
| `NVDA GF` | **Pass.** GF PNG saved (47,187 bytes), chart widget mounted, latest-quarter table in log (Revenue 96.22B +17.9%, Net income 59.69B +2.3%, Net margin 62.0%, Gross margin 75.0%). |
| `NVDA DES` | **Pass.** NVIDIA Corporation description + sector/industry/market-cap rendered. |
| `NVDA FA` | **Pass.** Income statement / balance sheet / cash flow tables rendered. |
| `NVDA CN` | **Pass.** Security header (NVDA NMS, 126.31, -4.90%, Vol 191M, O 130.77 H 132.89 L 125.41, 14:47 ET), tabs row, Top Ranked News (4) + Time Ordered News (10), orange headlines with white source/time columns, Suggested Functions footer. |
| `NVDA ANR` | **Pass.** Mean recommendation 1.66 (buy) across 59 analysts; trend table 0m/-1m/-2m/-3m rendered. |
| `NVDA HCP` | **Pass.** Last 10 sessions, e.g. Dec 10 126.22 -6.60 (-4.97%), Dec 9 132.82 +2.96 (+2.28%). |
| `WEI` | **Pass.** World panel rendered with 12 live rows. |
| `ECO` | **Pass.** "FRED_API_KEY is not set" message rendered, no invented events. |
| `BT NVDA SMA 50 200` | **Pass.** 2,513 bars, 2016-12-12 to 2026-12-10, 8 trades, split 2023-12-08. In-sample rule +45.32% / -37.59% / 1.14 vs B&H +54.43% / -66.36% / 1.12. OOS rule +33.17% / -47.53% / 0.83 vs B&H +38.42% / -47.53% / 0.89. Backtest engine untouched. |
| `HELP` | **Pass.** Full command list rendered (now includes GP/GF/ANR/HCP). |

### Bug found and fixed during the rebuild pilot

Removing and remounting a `HalfcellImage` on every GP/GF call left
Textual's pilot idle-wait (`_wait_for_screen`) timing out after the
second chart — the app itself worked (output was in the log), but the
screen never went idle. Fix: one persistent `HalfcellImage` widget is
composed once and reused by setting `.image` on each chart. Verified:
GP → GP → GF in sequence now all pass with the idle-wait returning in
~2s. Root cause is in textual-image/Textual's remove/remount path, not
in the app's data layer; the workaround is documented in `main.py`.

### Known limits found in the rebuild

- yfinance supplies **no delayed flag** on news items, so no `[Delayed]`
  labels are invented; EDGAR fallback rows are labelled `[Filing]`.
- yfinance financials carry **no EPS series** for NVDA (no "Diluted EPS"
  row in quarterly or annual frames; `quarterly_earnings` returns None),
  so the GF chart has no EPS line; trailing EPS (9.52) is shown in the
  table as a single current value from yfinance info.
- GF quarterly data lags: latest quarter returned Dec 10, 2026 was
  2026-07-31 (5 quarters total), not the Oct 2026 quarter.
- In-TUI chart resolution is cell-bound (~118x56 px at the default chart
  height); the saved PNG is full-res.
- Provider codes in CN are abbreviations derived from the actual provider
  name; variants (e.g. "Yahoo Finance Video") are normalized to the same
  code as the base provider (YF) by prefix matching.

## Environment at start

- `free -h`: 7.8 GiB total, **178 MiB free**, 323 MiB available. Disk: 143 GiB free.
- Python 3.12.3. Yahoo `query1` returned HTTP 429 on the first probe.

## Installs (all succeeded; no fallback needed for these)

| Package | Version | Notes |
|---|---|---|
| textual | 8.2.8 | |
| textual-dev | 1.8.0 | provides the `textual serve` command |
| textual-serve | 1.1.3 | |
| yfinance | 1.8.0 | first NVDA fetch timed out (crumb fetch, curl 28, 0 bytes); retry worked |
| pandas / numpy | 3.1.2 / 2.5.5 | |
| matplotlib | 3.11.2 | pulled in by vectorbt |
| vectorbt | 1.2.2 | installed cleanly |
| ccxt | 4.5.97 | installs, but Binance is geo-blocked on this VM (see below) |
| openbb (+ core 2.0.1) | 5.0.0 | installed cleanly in ~4.5 min. Downgraded rich 15.0.0 → 14.3.4; Textual still runs. Cosmetic conflict left: `ccxt 4.5.97 requires idna==3.18, but you have idna 3.21`. |
| Clones (`--depth 1`) | | `vendor/textual` 85M, `vendor/openbb` 259M |

## Data-source probes

| Probe | Result |
|---|---|
| Yahoo `query2` chart API, NVDA | **OK.** `regularMarketPrice 132.82`, `+2.279%` on 2026-12-09. |
| yfinance `yf.download('NVDA', 5d)` | **OK** on retry. Closes: Dec 7 130.87, Dec 8 129.86, Dec 9 132.82. |
| Stooq daily CSV | **Blocked.** JS browser-verification challenge page. Not used; Yahoo chart API is the fallback instead. |
| SEC EDGAR `data.sec.gov/submissions/CIK0001045810.json` | **OK.** Returns NVIDIA CORP, tickers [NVDA], Nasdaq. |
| Binance REST `api.binance.com/api/v3/ticker/price?symbol=BTCUSDT` | **Blocked.** `{"code": 0, "msg": "Service unavailable from a restricted location..."}`. ccxt Binance fails the same way; app falls back to yfinance BTC-USD/ETH-USD. |

## Direct data-layer tests (functions in main.py, live data)

- `_yf_history('NVDA','1y')`: 251 rows, source yfinance, last close 132.82 on 2026-12-09.
- `_quote('NVDA')`: 132.82 vs prev 129.86, +2.28%.
- `fetch_description('NVDA')`: "NVIDIA Corporation", summary starts "NVIDIA Corporation operates as a data center scale AI infrastructure company...".
- `fetch_financials('NVDA')`: income statement shape (37, 5).
- `fetch_news('NVDA')`: 10 headlines via yfinance, incl. "Nvidia lists losing Jensen Huang, investigations as new risk factors in delayed 10-Q filing" and "Nvidia board cuts CEO Jensen Huang's salary to $1 amid investigations".
- `fetch_world()`: all 12 rows returned via yfinance — S&P 500 7,258.07 (+0.01%), Dow 50,735.20 (-0.01%), Nasdaq 24,063.38 (+0.16%), Russell 2,734.85 (+0.68%), ES=F 7,217.50 (-0.61%), NQ=F 26,604.75 (-0.41%), EUR/USD 1.09 (+0.19%), GBP/USD 1.30 (+0.17%), USD/JPY 161.11 (+0.23%), 10Y 4.94 (-1.34%), BTC 48,878.87 (+3.34%), ETH 1,481.60 (+3.69%).
- `fetch_eco()` with no `FRED_API_KEY`: returns "FRED_API_KEY is not set" + instructions, no invented events. **Pass (by design).**
- `backtest_sma('NVDA', 50, 200)`: 2,512 bars, 2016-12-12 → 2026-12-09, 8 trades, split 2023-12-07, source yfinance, vectorbt available: True.
  - In-sample rule: CAGR +44.85%, MDD -37.59%, Sharpe 1.13, TotRet +1228.87%
  - In-sample B&H: CAGR +53.93%, MDD -66.36%, Sharpe 1.11, TotRet +1931.61%
  - Out-of-sample rule: CAGR +34.03%, MDD -47.53%, Sharpe 0.85, TotRet +141.22%
  - Out-of-sample B&H: CAGR +41.69%, MDD -47.53%, Sharpe 0.93, TotRet +185.05%

## Headless TUI pilot (`pilot_test.py`, Textual run_test, 120x40)

Exit code 0. All 8 commands typed into the real command line and executed.
Full log text per command is in `screenshots/pilot-*.txt`.

| Command | Result |
|---|---|
| `NVDA GP` | **Pass.** Chart rendered: last 132.82, chg +2.28%, SMA50 188.96, SMA200 200.87, 1y range lo 124.50 / hi 243.37, ASCII candles + SMA markers. Screenshot saved: `screenshots/nvda-gp.svg` (63,855 bytes, Rich terminal SVG, 1482x1026). |
| `NVDA DES` | **Pass.** NVIDIA Corporation description + sector/industry/market-cap rendered. |
| `NVDA FA` | **Pass.** Income statement / balance sheet / cash flow tables rendered (26,479 chars of log text). |
| `NVDA CN` | **Pass.** 10 real headlines rendered. |
| `WEI` | **Pass.** World panel rendered with the 12 live rows above. |
| `ECO` | **Pass.** "FRED_API_KEY is not set" message rendered, no invented events. |
| `BT NVDA SMA 50 200` | **Pass.** In-sample and out-of-sample rule vs B&H lines rendered with the numbers in the backtest section above. |
| `HELP` | **Pass.** Full command list rendered. |

Two pilot-script bugs were found and fixed during testing (not app bugs):
`App.export_text()` and `Screen.export_text()` do not exist in Textual 8.2.8;
the pilot now reads the RichLog strips (`log.lines[i].text`) and uses
`app.save_screenshot()` for the SVG.

## `textual serve` (browser)

- Command: `.venv/bin/textual serve --port 8000 main.py` (started with nohup).
- Server PID 9296, log `serve.log`: "Serving 'python main.py' on http://localhost:8000".
- Verified: `ss` shows LISTEN on 127.0.0.1:8000 and [::1]:8000; `curl http://127.0.0.1:8000/` → **HTTP 200**.
- Binds localhost only (textual-serve default), so the URL works from this machine's browser.
- Still running as a background process at the end of this build.

## Failures / fallbacks (summary)

1. Yahoo first fetch timed out / 429'd once — transient; retry + chart-API fallback cover it.
2. Stooq blocked by JS challenge — not used.
3. Binance / ccxt geo-blocked — crypto falls back to yfinance.
4. FRED key not set — ECO reports that, no invented calendar.
5. OpenBB installed but not used as the data path (yfinance direct is the verified path); documented in README.
6. Screenshot is SVG, not PNG — no SVG→PNG converter on this VM.
