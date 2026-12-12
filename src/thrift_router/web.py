"""
web.py - the local Thrift dashboard.

  thrift-router --web           (opens http://127.0.0.1:8765)

Four tabs: Audit (free scan of a project), Benchmark (test cheaper routes and
save a rule), Spending (budget, held reservations, rules) and Chat. The page
only listens on your own computer (127.0.0.1) and uses Python's built-in
web server. Paid actions are labelled on the page.
"""

import base64
import json
import re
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


def _json_safe(obj):
    return json.loads(json.dumps(obj, default=str))


def make_handler(thrift, port, project_dir=None):
    lock = threading.Lock()  # one paid action at a time from this page
    state = {"benchmark": None, "spec": None}
    project_dir = str(Path(project_dir or Path.cwd()).resolve())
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
                return self._send(200, {**thrift.info(), "sessions": list_sessions(project_dir), "project": project_dir,
                                        "examples": ["invoices", "invoices-hard"]})
            if url.path == "/api/spending":
                from . import ledger
                data = thrift.report_data(int(query.get("days", ["7"])[0]))
                return self._send(200, _json_safe({**data, "workloads": thrift.workloads, "notices": thrift.notices,
                                                   "held": ledger.held_reservations()}))
            if url.path == "/api/audit-report":
                # serve a saved audit report (only files inside the Thrift audits folder)
                from . import paths
                target = Path(query.get("path", [""])[0]).resolve()
                root = (paths.data_dir() / "audits").resolve()
                if root in target.parents and target.name == "report.html" and target.exists():
                    return self._send(200, target.read_bytes(), "text/html; charset=utf-8")
                return self._send(404, {"error": "not found"})
            if url.path == "/api/report":
                days = int(query.get("days", ["7"])[0])
                return self._send(200, thrift.report_data(days))
            if url.path == "/api/history":
                s = Session(query.get("session", ["web"])[0], project=project_dir)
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
                Session(body.get("session", "web"), project=project_dir).clear()
                return self._send(200, {"ok": True})
            if path == "/api/export":
                return self._export(body)
            if path == "/api/audit":
                return self._audit(body)
            if path == "/api/benchmark":
                return self._benchmark(body)
            if path == "/api/save-rule":
                return self._save_rule(body)
            if path == "/api/benchmark-draft":
                return self._benchmark_draft(body)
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
                                        files=paths_in,
                                        session=Session(body["session"], project=project_dir) if body.get("session") else None,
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

        def _audit(self, body):
            from .audit.report import run_audit, write_report
            folder = Path(body.get("project") or project_dir).expanduser()
            if not folder.is_dir():
                return self._send(400, {"error": f"Folder not found: {folder}"})
            with lock:
                try:
                    data = run_audit(folder, do_measure=bool(body.get("measure")), on_event=lambda m: None)
                except (BudgetExceeded, CannotEnforceBudget, SystemExit) as err:
                    return self._send(402, {"error": str(err)})
                run_dir, previous = write_report(data)
                state["audit"] = data
            return self._send(200, _json_safe({
                "findings": data["findings"], "answers": data["answers"], "plan": data["plan"],
                "calls": len(data["calls"]), "setup": data["setup"]["ranked"], "why": data["why"],
                "measurement": data.get("measurement"), "report": str(run_dir / "report.html"),
                "previous": previous["time"] if previous else None, "project": str(folder.resolve())}))

        def _benchmark_draft(self, body):
            from .audit import draft
            data = state.get("audit")
            if not data:
                return self._send(400, {"error": "Run an audit first."})
            try:
                f = draft.find(str(body.get("finding", "")), data)
                out = Path(data["project"]) / f"thrift-bench-{f['id'].lower()}"
                folder, spec = draft.write(f, out)
            except ValueError as err:
                return self._send(400, {"error": str(err)})
            return self._send(200, {"folder": str(folder), "text": draft.to_text(folder, spec)})

        def _benchmark(self, body):
            from .benchmark import example_path, load_spec, run_benchmark
            if not body.get("demo", True) and not thrift.demo and not body.get("confirm_paid"):
                return self._send(400, {"error": "A live benchmark makes paid calls. Tick the confirmation first."})
            try:
                spec = load_spec(example_path(body["example"]) if body.get("example") else body.get("spec"))
            except (OSError, ValueError, KeyError) as err:
                return self._send(400, {"error": f"Can't read the benchmark: {err}"})
            demo = thrift.demo or bool(body.get("demo", True))
            runner = thrift if demo == thrift.demo else None
            from . import ledger
            with lock, tempfile.TemporaryDirectory() as out:
                ledger_name = ledger.LEDGER_NAME  # a demo run must not switch a live dashboard to the demo ledger
                try:
                    report, _ = run_benchmark(spec, demo=demo, thrift=runner, max_usd=float(body.get("max_usd", 2)),
                                              out=out, on_event=lambda m: None)
                except (BudgetExceeded, CannotEnforceBudget, ValueError) as err:
                    return self._send(402, {"error": str(err)})
                finally:
                    ledger.LEDGER_NAME = ledger_name
            state["benchmark"], state["spec"] = report, spec
            slim = {k: v for k, v in report.items() if k != "rows"}
            slim["rows"] = {s: [{k: r.get(k) for k in ("input", "status", "cost_usd", "problems", "path", "judge")}
                                for r in rows] for s, rows in report["rows"].items()}
            return self._send(200, _json_safe(slim))

        def _save_rule(self, body):
            from .benchmark import save_rule
            if not state["benchmark"]:
                return self._send(400, {"error": "Run a benchmark first."})
            name = re.sub(r"[^A-Za-z0-9_-]", "_", body.get("name") or "")
            if not name:
                return self._send(400, {"error": "Give the rule a name."})
            try:
                file, rule = save_rule(name, state["benchmark"], state["spec"], body.get("strategy") or None)
            except ValueError as err:
                return self._send(400, {"error": str(err)})
            thrift.config.setdefault("workloads", {})[name] = rule
            return self._send(200, {"saved": str(file), "name": name, "route": [r["model"] for r in rule["route"]]})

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


def serve(thrift, port=8765, open_browser=True, project_dir=None):
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(thrift, port, project_dir))
    url = f"http://127.0.0.1:{port}"
    print(f"🪙 Thrift dashboard: {url}" + ("  (demo mode)" if thrift.demo else ""))
    print("Press Ctrl+C to stop.")
    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
