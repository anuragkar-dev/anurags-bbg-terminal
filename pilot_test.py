#!/usr/bin/env python3
"""Headless pilot test for the terminal.

Runs the Textual app with run_test(), types each command into the top
command line, waits for the (real, live) data to load, and dumps the
visible screen text + an SVG screenshot after NVDA GP.

Usage: .venv/bin/python pilot_test.py
Outputs: screenshots/nvda-gp.svg, screenshots/pilot-*.txt
"""

import asyncio
import sys

sys.path.insert(0, ".")

from main import TerminalApp

COMMANDS = [
    ("NVDA GP", 20, "screenshots/nvda-gp.svg"),
    ("NVDA DES", 15, None),
    ("NVDA FA", 15, None),
    ("NVDA CN", 15, None),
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


if __name__ == "__main__":
    asyncio.run(main())
