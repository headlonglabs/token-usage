"""Serve the dashboard to this computer only: python server.py, then open the printed URL."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import collector

PORT = 5480
STATIC = Path(__file__).parent / "static"
LOCK = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, body, kind="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", kind if kind.startswith("font/") else f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "max-age=604800" if kind.startswith("font/") else "no-store")
        self.end_headers()
        self.wfile.write(body)

    def local(self):
        """Turn away other websites that point a hostname at this port."""
        if self.headers.get("Host") in (f"127.0.0.1:{PORT}", f"localhost:{PORT}"):
            return True
        self.reply(403, b"{}")
        return False

    def do_GET(self):
        if not self.local():
            return
        if self.path == "/":
            self.reply(200, (STATIC / "index.html").read_bytes(), "text/html")
        elif self.path == "/roboto-flex.woff2":
            self.reply(200, (STATIC / "roboto-flex.woff2").read_bytes(), "font/woff2")
        elif self.path == "/api/usage":
            self.reply(200, json.dumps(collector.load()).encode())
        else:
            self.reply(404, b"{}")

    def do_POST(self):
        if not self.local():
            return
        if self.path != "/api/refresh" or self.headers.get("X-Token-Usage") != "1":
            self.reply(404, b"{}")
            return
        with LOCK:
            self.reply(200, json.dumps(collector.refresh()).encode())

    def log_message(self, *args):
        pass


def hourly():
    """Read the limits on the hour, so each day's share of the weekly limit is measured.
    The clock is checked every few seconds because the computer may sleep through an hour."""
    hour = None
    while True:
        if hour != (hour := time.localtime()[:4]):
            for wait in (0, 300):  # After waking up the network may need a moment.
                time.sleep(wait)
                try:
                    with LOCK:
                        problems = collector.refresh()["problems"]
                except Exception as error:
                    problems = error
                if not problems:
                    break
        time.sleep(5)


class Server(ThreadingHTTPServer):
    allow_reuse_address = False  # On Windows, reuse would let a second copy share the port.


if __name__ == "__main__":
    server = Server(("127.0.0.1", PORT), Handler)
    print(f"Token usage: http://127.0.0.1:{PORT}/", flush=True)
    threading.Thread(target=hourly, daemon=True).start()
    server.serve_forever()
