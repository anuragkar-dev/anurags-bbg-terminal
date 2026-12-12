# Changelog

## 0.4.0 — 2026-12-11

Audit-fix release. A read-only audit of 0.3.0 found correctness and
honesty defects across the backtest, technicals, KPI/XBRL/FC
pipeline, concurrency, security/privacy, data labelling,
dependencies/CI and tests; this release addresses them. Git history
was not examined by the audit, so secret/personal-data-in-history
questions are unanswered, not cleared.

- Backtest: true next-open fills (signal close t, fill open t+1,
  overnight gap never earned; next-close fallback), Adj Close
  total-return series, 0.2%/side costs (0.4% round trip) charged to
  rule and buy & hold with forced final liquidation, warmup excluded
  from both curves/clock, OOS boundary return and cost counted,
  strict argument validation, actual span reported (no "10y" label
  for short history), trades defined as position changes with
  entries reported separately, fill/price-series reported in the
  output. Previously published backtest numbers used the old
  semantics and are superseded. vectorbt removed.
- Technicals: GP fetches 5y; weekly MACD on completed weeks only;
  52-week high from intraday highs; RSI extremes fixed; Bollinger
  population std; true 20-session cross window.
- KPI/XBRL/FC: ticker whitelist; exact unit/dimension matching
  (typedMember included); amendments included; take rate
  quarterly-only; Uber MD&A structural parsing with unit checks; FC
  expected units, EPS never derived, valuation aligned by filing
  date with staleness limits; partial results cached ~5 minutes and
  labelled (complete 24h), atomic schema-v2 cache with validation;
  YoY n/a on negative base; period-end date labels.
- UI/concurrency: command generation token, header/WORLD in-flight
  guards, WORLD panel updates in place, unique screenshot filenames
  (`<ticker>-<kind>-<session>-<rand>.png`), DES short blocks render
  regardless of yfinance info, errors surfaced in the TUI.
- Privacy/security: `SEC_CONTACT_EMAIL` env var (placeholder
  `you@example.com`) replaces the hard-coded personal address;
  bounded HTTP reads; URL quoting; `.gitignore` covers pilot dumps
  and `.env.*`.
- Dependencies/CI: runtime deps trimmed to actual imports plus
  `tzdata` and pinned `idna`; `serve` and `research` optional
  extras; CI runs ruff (pinned 0.14.2) + offline tests on push/PR
  with read-only permissions and timeouts, live pilot
  manual/nightly.
- Tests: pilot asserts structural checks and exits non-zero on
  failure, writes logs to a temp dir by default; new deterministic
  offline unit tests (`tests/test_offline.py`, 38 tests) for the
  backtest, indicators, XBRL parser, Q4/YoY, FC rules, FINRA/Nasdaq
  parsers, market-status DST, and cache validation.

## 0.3.0 — 2026-12-10

- New command `KPI`: Qualtrim / Fiscal.ai-style company-specific metrics,
  one small real matplotlib chart per KPI (max 6), each titled with its
  latest value + YoY change, plus a compact latest-values table. Data is
  SEC EDGAR XBRL only (filing inline-XBRL instances for extension concepts
  and segment facts, company facts API for Adobe RPO, MD&A tables for
  Uber's untagged metrics) with a yfinance largest-items generic fallback;
  a KPI with no data is listed as omitted, never invented. Verified:
  UBER KPI renders all 5 (insurance reserves $13.71B Q3 2026, gross
  bookings $59.82B, trips 4.06B, MAPC 215M, take rate 24.7%), NVDA KPI
  renders Data Center / Gaming / ProViz / Automotive, AMZN KPI renders
  AWS / advertising / online stores / 3P seller / subscription.
- DES rebuilt to the Bloomberg DES screen: security header (same as CN),
  description, Company Information (incl. fiscal year end from SEC
  submissions), Market Data, Nasdaq Short Interest block (shares short,
  % of float, days to cover, prior settlement + change, settlement date)
  and FINRA daily Short Volume block (short / exempt / total volume,
  short % of volume, file date), Suggested Functions footer
  (GP, GF, KPI, FA, CN, ANR, HCP). Failed short-data sources render as
  unavailable, never stale numbers. Verified NVDA DES: 333,748,482 shares
  short, 1.44% of float, 1.0 days to cover, settlement 11/30/2026;
  Dec 9 short volume 24,298,351 / 107,722,647 = 22.6%.
- Pinned active-ticker header: once any ticker command runs, the top of
  the screen shows that ticker's price, $ and % change, refreshing every
  5 seconds (same yfinance quote fetch CN uses), updating only the header
  widget. It stays pinned across GP / DES / CN / FA / KPI switches, swaps
  ticker on a different ticker's command, and is left as-is by non-ticker
  commands. A failed refresh keeps the last good price with a `[stale]`
  marker.
- KPI fixes found by testing: y-axis formatter late-binding closure (every
  axis formatted as the last series' fmt), YoY now matched by date not
  index (series with Q4 gaps), Q4 derivation now accepts negative values
  when the annual value is negative (loss series), generic fallback dedupes
  near-identical yfinance rows and skips share-count rows.
- No new dependencies (stdlib regex/urllib only). KPI data cached 24h per
  ticker in `kpi_cache/`.
- Headless pilot extended to 14 commands: UBER KPI / NVDA KPI / AMZN KPI,
  NVDA DES short blocks, header persistence + 5s timer, plus the GP/GF/CN/
  FA/HELP regression. All pass (see TEST_LOG.md).

## 0.2.0 — 2026-12-10

Bloomberg-look rebuild (the all-amber look and the ASCII chart are gone).

- Palette is now Bloomberg-like: black background, white primary text,
  yellow sparingly (section titles, security-header price, active tab),
  orange for news headlines only, green up / red down, blue active tab,
  thin dark-gray `#333333` borders.
- GP renders a real matplotlib candlestick chart (green/red candles with
  wicks, volume bars, SMA20/50/200 overlays), saved as PNG and shown in
  the TUI with textual-image half-cells. No ASCII chart anywhere.
- GP carries a technicals strip with only the indicators Anurag uses:
  SMA 20/50/200, 50-vs-200 cross (event only if flipped in last 20
  sessions), distance from SMA200, RSI-14, MACD daily + weekly, Bollinger
  %B, Williams %R / CCI as oversold context only, distance from 52-week
  high, 1M/3M returns, relative volume, ATR(14) as % of price. Each line
  carries a one-line why it matters.
- New command GF: fundamentals graph (quarterly revenue / net income bars,
  margin lines, latest-values table), same rendering path as GP.
- CN redesigned to the Bloomberg CN screen: security header, tabs row,
  Top Ranked News + Time Ordered News, orange headlines with white source
  code + time columns, "Suggested Functions" footer.
- New commands ANR (analyst recommendations) and HCP (daily price changes,
  last 10 sessions).
- Backtest engine untouched. All 11 commands verified in the headless pilot.
- New dependencies: textual-image 0.14.4, Pillow 13.0.0.

## 0.1.0 — 2026-12-09

Initial build.

- Bloomberg-style terminal in Python (Textual): pure black background, amber
  `#FFB000` monospace text, thin amber borders, command line pinned to the
  top, status bar at the bottom with clock and US market-open status.
- Panels: WORLD (60s refresh), CHART (daily candles with SMA50/200), NEWS
  for the active ticker, BACKTEST (SMA rule vs buy & hold with equity curve,
  CAGR, max drawdown, Sharpe).
- Commands: `<TICKER> GP/DES/FA/CN`, `WEI`, `WORLD`, `ECO`, `BT <TICKER> SMA
  <fast> <slow>`, `HELP`, `Q/QUIT`.
- Data, free only: stocks via yfinance (direct), macro via FRED (key
  optional), filings via SEC EDGAR, crypto via Binance/ccxt with a yfinance
  fallback.
- Backtest rules: 0.1% fees + 0.1% slippage per trade, fills on the next bar,
  last 30% held out as out-of-sample.
- Verified with a headless Textual pilot: all 8 commands pass
  (see `TEST_LOG.md` and `screenshots/pilot-*.txt`).
- Known limitations at build time: OpenBB installed but not the data path,
  Binance/ccxt geo-blocked on the build VM, FRED key not set, screenshot is
  SVG not PNG. See README for details.
