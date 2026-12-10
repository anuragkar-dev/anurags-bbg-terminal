# Changelog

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
