# TEST LOG — Bloomberg-style terminal

Build date: Dec 10, 2026 (VM time ~04:00–04:20 UTC; Dec 9, 23:00–23:20 EST).
All prices below are live fetches from that run, not hardcoded values.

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
