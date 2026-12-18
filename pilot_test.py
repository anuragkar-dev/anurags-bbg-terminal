#!/usr/bin/env python3
"""Headless pilot test for the terminal (live data) + offline tests.

Live mode runs the Textual app with run_test(), types each command into
the top command line, waits for real data to load, and checks the
output structurally: labels present, values in plausible ranges,
chart PNGs created with unique filenames
(<ticker>-<kind>-<session>-<rand>.png, parsed from the printed
"Chart PNG:" path with a glob fallback), the WORLD panel updating in
place (not appended to the log), the pinned header, and the new
backtest output fields (fill model, price series, actual span,
trades definition). It deliberately does NOT hard-code live values
(share counts, percentages, dollar figures decay within days).

Every check is collected; the process exits non-zero if any check
fails, so CI/manual runs mean something.

Pilot log dumps go to a temp directory by default so a run never
overwrites tracked files. Override with --out-dir DIR or the
PILOT_OUT_DIR environment variable (e.g. --out-dir screenshots to
refresh the committed pilot-*.txt logs on purpose). Chart PNGs are
written by the app itself to screenshots/ with unique names.

Offline mode runs the deterministic unit tests in tests/ (no
network):  python pilot_test.py --offline

Usage: .venv/bin/python pilot_test.py [--out-dir DIR]
       .venv/bin/python pilot_test.py --offline
"""

import argparse
import asyncio
import os
import re
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

COMMANDS = [
    ("NVDA GP", 25),
    ("NVDA DES", 15),
    ("UBER KPI", 60),
    ("NVDA KPI", 45),
    ("AMZN KPI", 45),
    ("NVDA VAL", 60),
    ("COF VAL", 60),
    ("NVDA GF", 25),
    ("NVDA FA", 15),
    ("NVDA CN", 20),
    ("NVDA ANR", 15),
    ("NVDA HCP", 10),
    ("WEI", 15),
    ("ECO", 5),
    ("BT NVDA SMA 50 200", 30),
    ("HELP", 3),
]

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    ok = bool(ok)
    RESULTS.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" -- {detail}" if detail else ""))
    return ok


def log_text(app) -> str:
    log = app.query_one("#body")
    return "\n".join(s.text for s in log.lines)


def widget_text(app, selector: str) -> str:
    renderable = app.query_one(selector).render()
    return renderable.plain if hasattr(renderable, "plain") else str(renderable)


def find_chart_png(segment: str, ticker: str, kind: str, before: set) -> Path | None:
    """Chart PNG for a command: parse the printed path first, else
    glob screenshots/ for a new unique-named file."""
    for match in re.finditer(r"Chart PNG:\s*(\S+\.png)", segment):
        path = Path(match.group(1))
        if path.exists():
            return path
    shots = Path(__file__).resolve().parent / "screenshots"
    fresh = [p for p in shots.glob(f"{ticker.lower()}-{kind}-*.png") if p not in before]
    if fresh:
        return max(fresh, key=lambda p: p.stat().st_mtime)
    return None


def check_chart(app, segment: str, ticker: str, kind: str, before: set, label: str):
    png = find_chart_png(segment, ticker, kind, before)
    if not check(f"{label} chart PNG created", png is not None):
        return
    pattern = rf"{ticker.lower()}-{kind}-[0-9a-f]{{8}}-[0-9a-f]{{6}}\.png"
    check(
        f"{label} PNG filename is unique-form",
        re.fullmatch(pattern, png.name) is not None,
        png.name,
    )
    check(
        f"{label} PNG non-trivial size", png.stat().st_size > 10_000, f"{png.stat().st_size} bytes"
    )
    if kind == "kpi":
        # KPI renders native text panels in the TUI (half-cell image
        # panels were unreadable); PNG above is the full-res file.
        check(f"{label} text panels rendered", "\u2588" in segment and "max " in segment)
        return
    try:
        img = app.query_one("#chart_img")
        check(f"{label} chart widget mounted with image", img.image is not None)
    except Exception as e:
        check(f"{label} chart widget mounted with image", False, str(e))


def pct_in_range(segment: str, label_pattern: str, lo: float, hi: float) -> bool:
    match = re.search(label_pattern + r"[^0-9\-]*(-?\d+(?:\.\d+)?)%", segment)
    return match is not None and lo <= float(match.group(1)) <= hi


_BT_METRIC_RE = re.compile(
    r"CAGR\s+(n/a|[+-]?\d+(?:\.\d+)?%)\s+MDD\s+(n/a|[+-]?\d+(?:\.\d+)?%)\s+"
    r"Sharpe\s+(n/a|[+-]?\d+(?:\.\d+)?)\s+TotRet\s+(n/a|[+-]?\d+(?:\.\d+)?%)",
    re.I,
)


def bt_metrics_ok(segment: str) -> bool:
    """BT metric lines are numbers or n/a, never nan.

    Parses the actual metric lines (Rule/Buy&Hold x in-sample/OOS
    = 4) instead of substring-searching the segment: the old check
    ('"nan" not in segment.lower()') false-failed on 'yfinance'
    (yfi-NAN-ce) in the BT header even though every printed metric
    was numeric (Dec 11, 2026 pilot, 97/102). Whitespace is
    collapsed first so RichLog line wrapping cannot split a metric
    line. A standalone 'nan' token inside a metric line still
    fails, because it cannot match the numeric/n/a pattern."""
    flat = re.sub(r"\s+", " ", segment)
    matches = _BT_METRIC_RE.findall(flat)
    if len(matches) < 4:
        return False
    return all(not re.search(r"\bnan\b", " ".join(m), re.I) for m in matches)


async def run_cmd(pilot, app, cmd: str, wait: float) -> str:
    """Type a command, wait, return only the new log segment."""
    before_len = len(log_text(app))
    inp = app.query_one("#cmd")
    inp.focus()
    for ch in cmd:
        await pilot.press(ch)
    await pilot.press("enter")
    await pilot.pause(wait)
    return log_text(app)[before_len:]


async def main(out_dir: Path) -> int:
    from main import TerminalApp

    out_dir.mkdir(parents=True, exist_ok=True)
    print(f"Pilot output dir: {out_dir}")
    app = TerminalApp()
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(3)
        for cmd, wait in COMMANDS:
            shots = Path(__file__).resolve().parent / "screenshots"
            before_pngs = set(shots.glob("*.png")) if shots.exists() else set()
            started = time.monotonic()
            segment = await run_cmd(pilot, app, cmd, wait)
            safe = cmd.replace(" ", "_").replace("/", "_")
            (out_dir / f"pilot-{safe}.txt").write_text(segment)
            print(f"=== {cmd} ({len(segment)} new chars, {time.monotonic() - started:.0f}s) ===")
            print("\n".join(segment.splitlines()[-15:]))
            print()
            check(f"{cmd} produced output", len(segment.strip()) > 0)
            check(f"{cmd} did not crash", "Command failed (" not in segment)

            if cmd == "NVDA GP":
                check_chart(app, segment, "NVDA", "gp", before_pngs, "GP")
                check("GP header line", "GP NVDA" in segment)
                for label in (
                    "SMA 20/50/200",
                    "RSI(14)",
                    "MACD daily",
                    "MACD weekly",
                    "Bollinger %B",
                    "ATR(14)",
                ):
                    check(f"GP technicals has {label}", label in segment)
                check("header timer registered", app._header_timer is not None)
                check("header ticker is NVDA", app.header_ticker == "NVDA")
                check("header quote populated", app.header_quote is not None)
                header = widget_text(app, "#ticker_header")
                check(
                    "header shows price with $ and % change",
                    re.search(
                        r"NVDA\s+[\d,]+\.\d{2}\s+[+-][\d,]+\.\d{2} "
                        r"\([+-]?\d+\.\d{2}%\)",
                        header,
                    )
                    is not None,
                    header.strip(),
                )
                shot = out_dir / "nvda-gp.svg"
                app.save_screenshot(str(shot))
                check("GP SVG screenshot saved", shot.exists() and shot.stat().st_size > 0)
            elif cmd == "NVDA DES":
                check("header still NVDA after DES", "NVDA" in widget_text(app, "#ticker_header"))
                check("DES short interest block present", "SHORT INTEREST" in segment)
                check(
                    "DES shares short is a positive count",
                    re.search(r"Shares short\s+[\d,]{6,}", segment) is not None
                    or "Short interest unavailable" in segment,
                )
                check(
                    "DES % of float in (0, 100) when shown",
                    "% of float" not in segment or pct_in_range(segment, r"% of float", 0.0, 100.0),
                )
                check(
                    "DES settlement/source labelled",
                    "settlement" in segment or "unavailable" in segment,
                )
                check("DES short volume block present", "SHORT VOLUME" in segment)
                check(
                    "DES short % of volume in [0, 100] when shown",
                    "Short % of volume" not in segment
                    or pct_in_range(segment, r"Short % of volume", 0.0, 100.0)
                    or "n/a" in segment,
                )
            elif cmd == "UBER KPI":
                check_chart(app, segment, "UBER", "kpi", before_pngs, "UBER KPI")
                for label in ("Insurance reserves", "Gross bookings", "Take rate"):
                    check(f"UBER KPI has {label}", label in segment)
                check(
                    "UBER KPI insurance reserves is a $B-scale value",
                    re.search(r"Insurance reserves\s+\$[\d.]+B", segment) is not None,
                )
                check(
                    "UBER KPI take rate in (0, 100)%",
                    pct_in_range(segment, r"Take rate \(revenue / gross bookings\)", 0.0, 100.0),
                )
            elif cmd == "NVDA KPI":
                check_chart(app, segment, "NVDA", "kpi", before_pngs, "NVDA KPI")
                check("NVDA KPI Data Center chart", "Data Center revenue" in segment)
                # FY27 market-platform taxonomy: Edge Computing is
                # current-quarter; Gaming/ProViz/Automotive froze at
                # FY26 Q4 and must not be presented as current.
                check("NVDA KPI Edge Computing chart", "Edge Computing revenue" in segment)
                check(
                    "NVDA KPI no stale Gaming series",
                    "Gaming revenue" not in segment,
                )
            elif cmd == "AMZN KPI":
                check_chart(app, segment, "AMZN", "kpi", before_pngs, "AMZN KPI")
                check("AMZN KPI AWS chart", "AWS net sales" in segment)
                check("AMZN KPI advertising chart", "Advertising services revenue" in segment)
            elif cmd == "NVDA VAL":
                check_chart(app, segment, "NVDA", "kpi", before_pngs, "NVDA VAL")
                check("VAL drawdown card", "Drawdown from ATH" in segment)
                check(
                    "VAL forward P/E current-only marker (or explicit n/a)",
                    "current only" in segment or "forward n/a" in segment,
                )
                # Valuation history must actually exist for NVDA:
                # latest-filed dedupe once collapsed these to
                # 'history too thin' omissions.
                for label in ("Price / sales (TTM)", "Price / book", "EV/EBITDA"):
                    check(f"NVDA VAL {label} present", label in segment)
                    check(
                        f"NVDA VAL {label} not omitted as thin",
                        f"{label} (history too thin)" not in segment
                        and f"{label} (operating income" not in segment,
                    )
            elif cmd == "COF VAL":
                check_chart(app, segment, "COF", "kpi", before_pngs, "COF VAL")
                check("COF VAL ROE card (bank layout)", "ROE (TTM)" in segment)
                check("COF VAL tangible book", "tangible $" in segment)
            elif cmd == "NVDA GF":
                check_chart(app, segment, "NVDA", "gf", before_pngs, "GF")
            elif cmd == "WEI":
                panel = app.query_one("#world_panel")
                check("WORLD panel visible", panel.styles.display == "block")
                panel_text = widget_text(app, "#world_panel")
                check(
                    "WORLD panel has index rows",
                    "S&P 500" in panel_text and "BTC" in panel_text,
                    panel_text.splitlines()[0] if panel_text else "empty",
                )
                check("WORLD rows not appended to log", "S&P 500" not in segment)
            elif cmd == "ECO":
                check(
                    "ECO states FRED key status or lists releases",
                    "FRED_API_KEY is not set" in segment or "ECO" in segment,
                )
            elif cmd == "BT NVDA SMA 50 200":
                check(
                    "BT reports next-open fill", "next open" in segment or "next close" in segment
                )
                check("BT reports price series", "Adj Close" in segment or "price only" in segment)
                check(
                    "BT reports actual span",
                    re.search(r"\d+\.\dy actual span", segment) is not None,
                )
                check("BT reports trades definition", "position changes" in segment)
                check("BT cost per side shown", "0.20%/side" in segment)
                check(
                    "BT in-sample and OOS sections",
                    "IN-SAMPLE" in segment and "OUT-OF-SAMPLE" in segment,
                )
                check(
                    "BT metrics are numbers or n/a, never nan",
                    bt_metrics_ok(segment),
                )
                check(
                    "BT header untouched (still NVDA)", "NVDA" in widget_text(app, "#ticker_header")
                )
            elif cmd == "HELP":
                check("HELP lists commands", "COMMANDS" in segment)
                check("header still NVDA after HELP", "NVDA" in widget_text(app, "#ticker_header"))

    failed = [name for name, ok, _ in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed.")
    if failed:
        print("FAILED checks:")
        for name in failed:
            print(f"  - {name}")
        return 1
    return 0


def run_offline() -> int:
    import unittest

    suite = unittest.defaultTestLoader.discover(str(Path(__file__).resolve().parent / "tests"))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--offline", action="store_true", help="run deterministic offline unit tests only"
    )
    parser.add_argument(
        "--out-dir",
        default=os.environ.get("PILOT_OUT_DIR"),
        help="pilot log output dir (default: a temp dir; env PILOT_OUT_DIR also works)",
    )
    args = parser.parse_args()
    if args.offline:
        sys.exit(run_offline())
    out = Path(args.out_dir) if args.out_dir else Path(tempfile.mkdtemp(prefix="bbg-pilot-"))
    sys.exit(asyncio.run(main(out)))
