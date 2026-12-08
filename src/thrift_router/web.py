"""
web.py - a small local web page for Thrift.

  thrift-router --web           (opens http://127.0.0.1:8765)

The page only listens on your own computer (127.0.0.1). It has a chat box,
mode buttons, file upload, the decision label on every answer and a live
cost chart. It uses only Python's built-in web server.
"""

import base64
import json
import tempfile
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .accounting import BudgetExceeded, CannotEnforceBudget
from .files import FileError, save_answer
from .memory import Session, list_sessions

CONTENT_TYPES = {".md": "text/markdown", ".txt": "text/plain", ".html": "text/html",
                 ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}


def make_handler(thrift, port):
    lock = threading.Lock()  # one request at a time keeps the log file safe
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    page = resources.files("thrift_router").joinpath("web/index.html").read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, status, body, content_type="application/json", extra=None):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            for key, value in (extra or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(data)

        def _host_ok(self):
            # blocks other websites from using your Thrift (DNS rebinding)
            return self.headers.get("Host") in allowed_hosts

        def do_GET(self):
            if not self._host_ok():
                return self._send(403, {"error": "forbidden"})
            url = urlparse(self.path)
            query = parse_qs(url.query)
            if url.path == "/":
                return self._send(200, page, "text/html; charset=utf-8")
            if url.path == "/api/info":
                return self._send(200, {**thrift.info(), "sessions": list_sessions()})
            if url.path == "/api/report":
                days = int(query.get("days", ["7"])[0])
                return self._send(200, thrift.report_data(days))
            if url.path == "/api/history":
                s = Session(query.get("session", ["web"])[0])
                return self._send(200, {"messages": s.messages, "summary": s.summary})
            return self._send(404, {"error": "not found"})

        def do_POST(self):
            # the custom header stops other websites from sending requests here
            if not self._host_ok() or self.headers.get("X-Thrift") != "1":
                return self._send(403, {"error": "forbidden"})
            length = int(self.headers.get("Content-Length", 0))
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except json.JSONDecodeError:
                return self._send(400, {"error": "bad JSON"})
            path = urlparse(self.path).path
            if path == "/api/ask":
                return self._ask(body)
            if path == "/api/clear":
                Session(body.get("session", "web")).clear()
                return self._send(200, {"ok": True})
            if path == "/api/export":
                return self._export(body)
            return self._send(404, {"error": "not found"})

        def _ask(self, body):
            with tempfile.TemporaryDirectory() as folder, lock:
                paths_in = []
                for f in body.get("files", []):
                    name = Path(f["name"]).name or "file"
                    target = Path(folder) / name
                    target.write_bytes(base64.b64decode(f["data"]))
                    paths_in.append(str(target))
                try:
                    result = thrift.ask(body.get("prompt", ""), mode=body.get("mode") or None,
                                        files=paths_in, session=body.get("session") or None,
                                        allow_over_budget=bool(body.get("allow_over_budget")))
                except CannotEnforceBudget as err:
                    return self._send(402, {"error": str(err), "budget": False})
                except BudgetExceeded as err:
                    return self._send(402, {"error": str(err), "budget": True})
                except (FileError, ValueError) as err:
                    return self._send(400, {"error": str(err)})
                except Exception as err:  # show API problems on the page
                    return self._send(500, {"error": f"{type(err).__name__}: {err}"})
            return self._send(200, result.to_dict())

        def _export(self, body):
            fmt = body.get("format", "md")
            if f".{fmt}" not in CONTENT_TYPES:
                return self._send(400, {"error": "unknown format"})
            with tempfile.TemporaryDirectory() as folder:
                target = Path(folder) / f"thrift-answer.{fmt}"
                try:
                    save_answer(body.get("text", ""), target)
                except FileError as err:
                    return self._send(400, {"error": str(err)})
                data = target.read_bytes()
            return self._send(200, data, CONTENT_TYPES[f".{fmt}"],
                              {"Content-Disposition": f'attachment; filename="thrift-answer.{fmt}"'})

    return Handler


def serve(thrift, port=8765, open_browser=True):
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(thrift, port))
    url = f"http://127.0.0.1:{port}"
    print(f"🪙 Thrift web page: {url}" + ("  (demo mode)" if thrift.demo else ""))
    print("Press Ctrl+C to stop.")
    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
