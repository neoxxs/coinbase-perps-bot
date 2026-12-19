"""
Tiny local web dashboard. The bot calls start() once; then open http://localhost:8050
It only listens on your own computer (127.0.0.1), so nobody else can see it.
"""

from __future__ import annotations

import json
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

HTML = Path(__file__).with_name("dashboard.html")
REPLAY = Path(__file__).with_name("replay.json")
PORT = 8050
_latest: dict[str, Any] = {}   # snapshot published by the bot (plain data only)
_lock = threading.Lock()


def publish(state: dict[str, Any]) -> None:
    """Called from the bot's own thread; the web server only ever reads this copy."""
    data = json.dumps(state)
    with _lock:
        _latest["json"] = data


def start(open_browser: bool = True) -> str | None:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.path.startswith("/api/state"):
                with _lock:
                    body = _latest.get("json", '{"error": "starting"}').encode()
                self._send(body, "application/json")
            elif self.path.startswith("/replay.json"):
                if REPLAY.exists():
                    self._send(REPLAY.read_bytes(), "application/json")
                else:
                    self.send_error(404, "Run: python backtest.py")
            elif self.path.split("?")[0] in ("/", "/index.html"):
                self._send(HTML.read_bytes(), "text/html; charset=utf-8")
            else:
                self.send_error(404)

        def _send(self, body: bytes, ctype: str) -> None:
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: Any) -> None:  # keep the terminal quiet
            pass

    try:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        return None  # port busy (another copy running?)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://localhost:{PORT}"
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    return url
