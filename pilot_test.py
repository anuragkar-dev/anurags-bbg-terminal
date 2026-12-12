#!/usr/bin/env python3
"""Headless pilot test for the terminal.

Runs the Textual app with run_test(), types each command into the top
command line, waits for the (real, live) data to load, and dumps the
visible screen text + an SVG screenshot after NVDA GP.

GP/GF render real matplotlib candlestick/fundamentals charts to PNG and
show them in the TUI with a textual-image half-cell widget; the pilot
checks the PNG files exist and the chart widget is mounted with an image.
There is no ASCII chart anywhere.

KPI checks: UBER KPI must render the insurance-reserves chart with real
values ($13.71B latest, Q3 2026); NVDA KPI and AMZN KPI must render their
segment charts. DES checks: NVDA DES must show the Nasdaq short interest
block (333,748,482 shares, 1.44% of float, ~1.0 days to cover, settlement
11/30/2026) and the FINRA daily short volume block (Dec 9, 22.6%).

Header checks: after NVDA GP the pinned #ticker_header must show NVDA
with a price and $ + % change; after NVDA DES it must still show NVDA
(the header survives command switches); the 5s refresh timer must be
registered and a refresh tick must have populated the quote.

Usage: .venv/bin/python pilot_test.py
Outputs: screenshots/nvda-gp.svg, screenshots/nvda-gp.png,
screenshots/nvda-gf.png, screenshots/uber-kpi.png,
screenshots/nvda-kpi.png, screenshots/amzn-kpi.png,
screenshots/nvda-fc.png, screenshots/cof-fc.png,
screenshots/pilot-*.txt
"""

import asyncio
import re
import sys
from pathlib import Path

sys.path.insert(0, ".")

from main import TerminalApp

COMMANDS = [
    ("NVDA GP", 25, "screenshots/nvda-gp.svg"),
    ("NVDA DES", 15, None),
    ("UBER KPI", 60, None),
    ("NVDA KPI", 45, None),
    ("AMZN KPI", 45, None),
    ("NVDA FC", 60, None),
    ("COF FC", 60, None),
    ("NVDA GF", 25, None),
    ("NVDA FA", 15, None),
    ("NVDA CN", 20, None),
    ("NVDA ANR", 15, None),
    ("NVDA HCP", 10, None),
    ("WEI", 15, None),
    ("ECO", 5, None),
    ("BT NVDA SMA 50 200", 30, None),
    ("HELP", 3, None),
]


async def run_cmd(pilot, app, cmd, wait, shot):
    inp = app.query_one("#cmd")
    inp.focus()
    for ch in cmd:
        await pilot.press(ch)
    await pilot.press("enter")
    await pilot.pause(wait)
    # Full log text (not just the visible screen) via RichLog strips.
    log = app.query_one("#body")
    text = "\n".join(s.text for s in log.lines)
    if shot:
        app.save_screenshot(shot)
        print(f"[shot] saved {shot}")
    return text


def header_text(app) -> str:
    widget = app.query_one("#ticker_header")
    renderable = widget.render()
    return renderable.plain if hasattr(renderable, "plain") else str(renderable)


async def main():
    app = TerminalApp()
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(3)
        for cmd, wait, shot in COMMANDS:
            text = await run_cmd(pilot, app, cmd, wait, shot)
            safe = cmd.replace(" ", "_").replace("/", "_")
            with open(f"screenshots/pilot-{safe}.txt", "w") as f:
                f.write(text)
            print(f"=== {cmd} (screen chars: {len(text)}) ===")
            # print the tail of the screen so the run log shows real output
            print("\n".join(text.splitlines()[-25:]))
            print()
            if cmd == "NVDA GP":
                png = Path("screenshots/nvda-gp.png")
                print(
                    f"[check] GP PNG exists: {png.exists()}  size: {png.stat().st_size if png.exists() else 0}"
                )
                try:
                    img = app.query_one("#chart_img")
                    print(f"[check] chart widget mounted, image set: {img.image is not None}")
                except Exception as e:
                    print(f"[check] chart widget NOT mounted: {e}")
                # Pinned active-ticker header: 5s timer registered, NVDA
                # price with $ and % change after the first ticker command.
                print(f"[check] header timer registered: {app._header_timer is not None}")
                print(f"[check] header ticker: {app.header_ticker}")
                print(f"[check] header quote populated: {app.header_quote is not None}")
                print(f"[check] header text: {header_text(app)!r}")
            if cmd == "NVDA DES":
                # Header must survive the command switch (GP -> DES).
                ht = header_text(app)
                print(f"[check] header still NVDA after DES: {'NVDA' in ht}")
                print(f"[check] header text after DES: {ht!r}")
                print(f"[check] DES short interest 333,748,482: {'333,748,482' in text}")
                print(f"[check] DES settlement 11/30/2026: {'11/30/2026' in text}")
                print(f"[check] DES 1.44% of float: {'1.44%' in text}")
                print(f"[check] DES short volume block: {'SHORT VOLUME' in text}")
                print(f"[check] DES short 22.6% of volume: {'22.6%' in text}")
            if cmd == "UBER KPI":
                png = Path("screenshots/uber-kpi.png")
                print(
                    f"[check] UBER KPI PNG exists: {png.exists()}  size: {png.stat().st_size if png.exists() else 0}"
                )
                print(f"[check] UBER KPI insurance reserves chart: {'Insurance reserves' in text}")
                print(f"[check] UBER KPI $13.71B latest: {'$13.71B' in text}")
                print(f"[check] UBER KPI gross bookings: {'Gross bookings' in text}")
                print(f"[check] UBER KPI take rate: {'Take rate' in text}")
                print(f"[check] UBER KPI no omissions: {'Omitted' not in text}")
                try:
                    img = app.query_one("#chart_img")
                    print(f"[check] chart widget mounted, image set: {img.image is not None}")
                except Exception as e:
                    print(f"[check] chart widget NOT mounted: {e}")
            if cmd == "NVDA KPI":
                png = Path("screenshots/nvda-kpi.png")
                print(
                    f"[check] NVDA KPI PNG exists: {png.exists()}  size: {png.stat().st_size if png.exists() else 0}"
                )
                print(f"[check] NVDA KPI Data Center chart: {'Data Center revenue' in text}")
                print(f"[check] NVDA KPI Gaming chart: {'Gaming revenue' in text}")
            if cmd == "AMZN KPI":
                png = Path("screenshots/amzn-kpi.png")
                print(
                    f"[check] AMZN KPI PNG exists: {png.exists()}  size: {png.stat().st_size if png.exists() else 0}"
                )
                print(f"[check] AMZN KPI AWS chart: {'AWS net sales' in text}")
                print(
                    f"[check] AMZN KPI advertising chart: {'Advertising services revenue' in text}"
                )
            if cmd == "NVDA FC":
                png = Path("screenshots/nvda-fc.png")
                print(
                    f"[check] FC PNG exists: {png.exists()}  size: {png.stat().st_size if png.exists() else 0}"
                )
                print(f"[check] FC drawdown card: {'Drawdown from ATH' in text}")
                print(
                    f"[check] FC forward P/E current only: {'forward' in text and 'current only' in text}"
                )
                try:
                    img = app.query_one("#chart_img")
                    print(f"[check] chart widget mounted, image set: {img.image is not None}")
                except Exception as e:
                    print(f"[check] chart widget NOT mounted: {e}")
            if cmd == "COF FC":
                png = Path("screenshots/cof-fc.png")
                print(
                    f"[check] COF FC PNG exists: {png.exists()}  size: {png.stat().st_size if png.exists() else 0}"
                )
                print(f"[check] COF FC ROE card: {'ROE (TTM)' in text}")
                print(f"[check] COF FC tangible book: {'tangible $' in text}")
            if cmd == "NVDA GF":
                png = Path("screenshots/nvda-gf.png")
                print(
                    f"[check] GF PNG exists: {png.exists()}  size: {png.stat().st_size if png.exists() else 0}"
                )
                try:
                    img = app.query_one("#chart_img")
                    print(f"[check] chart widget mounted, image set: {img.image is not None}")
                except Exception as e:
                    print(f"[check] chart widget NOT mounted: {e}")
            if cmd == "HELP":
                # Header must still be on the last ticker after HELP.
                print(f"[check] header still NVDA after HELP: {'NVDA' in header_text(app)}")
                # Header price must carry $ and % change (e.g. -6.60 (-4.97%)).
                print(
                    "[check] header has $ and % change: "
                    f"{bool(re.search(r'[+-]\d+\.\d+ \([+-]?\d+\.\d+%\)', header_text(app)))}"
                )


if __name__ == "__main__":
    asyncio.run(main())
