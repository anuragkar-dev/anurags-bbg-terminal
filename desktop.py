"""Qualterm desktop: local web UI over main.py data logic.

Run: python desktop.py  (opens browser at http://127.0.0.1:8765)
Packaged Mac app: see DESKTOP.md (PyInstaller + pywebview).
"""

import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import main as q

ROOT = Path(__file__).resolve().parent
SHOTS = ROOT / "screenshots"
SHOTS.mkdir(exist_ok=True)

PAGE = """<!doctype html><title>Qualterm</title>
<body style="background:#000;color:#fff;font-family:monospace;margin:24px">
<h1 style="color:#FFA500">Qualterm</h1>
<input id=t value=NFLX style="font-size:18px">
<button onclick="go('fundamentals')">KPI Fundamentals</button>
<button onclick="go('metrics')">KPI Metrics / VAL</button>
<pre id=out></pre><img id=img style="max-width:100%">
<script>
async function go(tab){
 const t=document.getElementById('t').value.toUpperCase();
 out.textContent='loading '+t+' '+tab+'...';
 const r=await fetch('/api/kpi?ticker='+t+'&tab='+tab);
 const d=await r.json();
 out.textContent=(d.lines||[]).join('\\n')+(d.error?'\\n'+d.error:'');
 img.src=d.png?('/shots/'+d.png):'';
}
go('fundamentals');
</script></body>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, body, ctype="text/html"):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/":
            return self._send(PAGE)
        if u.path.startswith("/shots/"):
            p = SHOTS / Path(u.path).name
            if p.exists():
                return self._send(p.read_bytes(), "image/png")
            self.send_error(404)
            return
        if u.path == "/api/kpi":
            qs = parse_qs(u.query)
            ticker = (qs.get("ticker") or ["NFLX"])[0].upper()
            tab = (qs.get("tab") or ["fundamentals"])[0]
            try:
                data = q.fetch_kpi(ticker)
                fc = q.fetch_fiscal(ticker)
                png = q._unique_png(ticker, "kpi")
                _, lines = q.render_kpi_screen(ticker, data.get("series", []), fc, png, tab=tab)
                rows = [f"KPI {ticker} {tab} -- latest values"]
                for s in data.get("series", []):
                    pts = s["points"]
                    rows.append(
                        f"  {s['label']:<42}{q._fmt_kpi_value(pts[-1][1], s['fmt']):>12}  [{s['source']}]"
                    )
                    if s.get("note"):
                        rows.append(f"  {s['label']}: {s['note']}")
                return self._send(
                    json.dumps({"lines": rows + lines, "png": png.name}), "application/json"
                )
            except Exception as e:
                return self._send(
                    json.dumps({"error": f"{type(e).__name__}: {e}"}), "application/json"
                )
        self.send_error(404)


def main():
    server = HTTPServer(("127.0.0.1", 8765), Handler)
    url = "http://127.0.0.1:8765"
    print(f"Qualterm desktop at {url}")
    try:
        import webview

        webview.create_window("Qualterm", url, width=1400, height=900)
        import threading

        threading.Thread(target=server.serve_forever, daemon=True).start()
        webview.start()
    except ImportError:
        import webbrowser

        webbrowser.open(url)
        server.serve_forever()


if __name__ == "__main__":
    main()
