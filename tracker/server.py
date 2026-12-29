"""A small web server for the map. It listens on this computer only."""
from __future__ import annotations

import json
import mimetypes
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import config, live, state

_cache = {"at": 0.0, "body": b""}
_lock = threading.Lock()


def current_state() -> bytes:
    with _lock:
        if time.time() - _cache["at"] > 60:
            _cache["body"] = json.dumps(state.build(), separators=(",", ":")).encode()
            _cache["at"] = time.time()
        return _cache["body"]


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        # Refuse other host names, so that no website can read this through the browser.
        if (self.headers.get("Host") or "").split(":")[0] not in ("localhost", "127.0.0.1"):
            return self.reply(403, b"Forbidden", "text/plain")
        path = self.path.split("?")[0]
        if path == "/api/state":
            try:
                return self.reply(200, current_state(), "application/json")
            except Exception as err:
                self.log_error("state failed: %r", err)
                return self.reply(500, json.dumps({"error": str(err)}).encode(), "application/json")
        root = config.WEB.resolve()
        target = (root / (path.lstrip("/") or "index.html")).resolve()
        if root not in target.parents or not target.is_file():
            return self.reply(404, b"Not found", "text/plain")
        kind = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        self.reply(200, target.read_bytes(), {"text/javascript": "text/javascript"}.get(kind, kind))

    def reply(self, code, body, kind):
        self.send_response(code)
        self.send_header("Content-Type", kind + ("; charset=utf-8" if kind.startswith("text/") else ""))
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def poll_forever(interval_h=6.0):
    while True:
        db = live.connect()
        try:
            api = live.client(db)
            if api is None:
                print("No VESSELAPI_KEY in .env, so positions come from the schedule only.")
                return
            shipments, _ = state.load_shipments()
            now = live.datetime.now(live.UTC)
            names = state.watchlist(shipments, now, state.finished_ships(shipments, db, now))
            live.poll(names, db, api)
            _cache["at"] = 0.0
        except live.ApiProblem as err:
            print(f"Live lookup stopped: {err}")
        except Exception as err:      # keep the map running whatever happens
            print(f"Live lookup failed: {err!r}")
        finally:
            db.close()
        time.sleep(interval_h * 3600)


def serve(port=8050, open_browser=False):
    mimetypes.add_type("text/javascript", ".js")   # Windows sometimes has this wrong
    if sys.platform == "win32":
        # Windows would otherwise let two copies share the port, and the old
        # one could keep answering.
        ThreadingHTTPServer.allow_reuse_address = False
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError:
        raise SystemExit(f"Port {port} is in use. The app is probably running in another window: close that one first.")
    threading.Thread(target=poll_forever, daemon=True).start()
    print(f"Map: http://localhost:{port}   (Ctrl+C to stop)")
    if open_browser:
        webbrowser.open(f"http://localhost:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.server_close()
