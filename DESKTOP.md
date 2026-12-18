# Qualterm desktop (Mac)

Full-resolution charts in a native window. Reuses main.py data
logic: KPI Fundamentals/Metrics, VAL, adjusted FCF, anomalies.

## Run from source
    python3.12 -m venv .venv
    .venv/bin/pip install -r requirements.txt pywebview
    .venv/bin/python desktop.py

Without pywebview it opens http://127.0.0.1:8765 in your browser.

## Build Qualterm.app
    .venv/bin/pip install pyinstaller pywebview
    .venv/bin/pyinstaller --windowed --name Qualterm \
      --collect-all textual_image --collect-all yfinance desktop.py
    open dist/Qualterm.app

First launch: right-click Qualterm.app, Open, to pass Gatekeeper
(unsigned local build).
