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
import os
import re
import tempfile
import threading
import webbrowser
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .accounting import BudgetExceeded, CannotEnforceBudget
from .files import FileError, save_answer
from .memory import Session, list_sessions

CONTENT_TYPES = {".md": "text/markdown; charset=utf-8", ".txt": "text/plain; charset=utf-8",
                 ".html": "text/html; charset=utf-8",
                 ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                 ".pdf": "application/pdf",
                 ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
                 ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
MAX_BODY = 40 * 1024 * 1024      # the largest request the page may send (attachments are base64)
MAX_FILE = 20 * 1024 * 1024      # the largest single attachment once decoded (the same as the CLI)
MAX_FILES = 10
MAX_TEXT = 2 * 1024 * 1024       # the largest text to export


def _json_safe(obj):
    return json.loads(json.dumps(obj, default=str))


from .audit.scan import PRIVATE_DIRS as PRIVATE_PARTS  # one list for the page and the scan


def _sensitive(folder):
    """Folders a project audit should never walk: any private folder anywhere in the path (checked
    first, so a temporary folder doesn't excuse it), the whole home folder, drive roots and system
    folders. Names are compared without case, as Windows and macOS do."""
    folder = Path(folder)
    temp = Path(tempfile.gettempdir()).resolve()
    in_temp = folder == temp or temp in folder.parents
    # inside the temporary folder only the part below it counts (Windows keeps it under AppData)
    parts = folder.relative_to(temp).parts if in_temp else folder.parts
    if any(part.casefold() in PRIVATE_PARTS for part in parts):
        return True
    home = Path.home().resolve()
    if folder == home or folder.parent == folder:
        return True
    if in_temp:  # an ordinary temporary folder (macOS keeps them under /private)
        return False
    norm = os.path.normcase(str(folder))
    system = ("/etc", "/usr", "/bin", "/sbin", "/var", "/system", "/private", "c:\\windows", "c:\\program files",
              "c:\\program files (x86)")
    return any(norm == os.path.normcase(x) or norm.startswith(os.path.normcase(x).rstrip("\\/") + os.sep)
               for x in system)


def _nexus_brief(w, state):
    live = state["nexus"].get(w["run_id"]) or {}
    return {"id": w["run_id"], "goal": w["goal"][:120], "mode": w["mode"], "mode_used": w.get("mode_used"),
            "status": w["status"], "spent_usd": w.get("spent_usd"), "max_usd": w["limits"]["max_usd"],
            "tasks": len(w.get("tasks", [])), "verdict": (w.get("result") or {}).get("verdict"),
            "started_at": w.get("started_at"), "running": bool(live.get("thread") and live["thread"].is_alive()),
            "outside": list(w.get("guests") or []), "backend": w.get("backend")}


PAID_WAIT = 2.0  # seconds a request waits for another paid action on this page before it is told to try later


class _Busy(Exception):
    pass


def make_handler(thrift, port, project_dir=None):
    lock = threading.Lock()  # one paid action at a time from this page, Nexus runs included
    state = {"benchmark": None, "spec": None, "nexus": {}}  # nexus: run_id -> {"thread", "lines"}
    project_dir = str(Path(project_dir or Path.cwd()).resolve())
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    page = resources.files("thrift_router").joinpath("web/index.html").read_bytes()

    from .providers import available, comparison, single_example

    def chat_session(name):
        prefix = thrift.backend + "-" if thrift.backend in ("openai", "codex") else ""
        return Session(prefix + name, project=project_dir)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        @contextmanager
        def _paid(self, ledger_name=None):
            """Hold the page's paid-action lock (shared with Nexus runs) and pin this thread's ledger. Waits
            briefly, then refuses: a long Nexus run must never leave a request hanging."""
            from . import ledger
            name = ledger_name or thrift.ledger_name
            if name == ledger.DEMO_LEDGER and not thrift.demo:
                # a practice run on a live page spends nothing and writes only the demo ledger, so it needs no
                # turn: it can run beside a live job without touching that job's records
                with ledger.using(name):
                    yield
                return
            if not lock.acquire(timeout=PAID_WAIT):
                raise _Busy()
            try:
                with ledger.using(name):
                    yield
            finally:
                lock.release()

        def _busy(self):
            return self._send(409, {"error": "Another paid action is running on this page (for example a Nexus "
                                             "run). Wait for it to finish, or pause it, then try again.",
                                    "busy": True})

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
                return self._send(200, {**thrift.info(), "backend": thrift.backend, "providers": available(), "sessions": list_sessions(project_dir), "project": project_dir,
                                        "examples": ["invoices", "invoices-hard"]})
            if url.path == "/api/spending":
                from . import ledger
                data = thrift.report_data(int(query.get("days", ["7"])[0]))
                return self._send(200, _json_safe({**data, "workloads": thrift.workloads, "notices": thrift.notices,
                                                   "held": thrift.books.held_reservations()}))
            if url.path == "/api/nexus":
                from . import nexus
                cfg = thrift.config
                outside = [{"name": g, "label": v["label"], "on": nexus.guests.enabled(g, cfg),
                            "about": nexus.guests.describe(g, cfg)} for g, v in nexus.guests.GUESTS.items()]
                return self._send(200, _json_safe({"runs": [_nexus_brief(w, state) for w in nexus.runs()[:30]],
                                                   "demo": thrift.demo, "modes": list(nexus.MODES),
                                                   "guests": outside, "privacy": nexus.guests.PRIVACY,
                                                   "backend": getattr(thrift, "backend", "api")}))
            if url.path == "/api/nexus/run":
                from . import nexus
                w = nexus.load(query.get("id", [""])[0])
                if not w:
                    return self._send(404, {"error": "No Nexus run with that id."})
                live = state["nexus"].get(w["run_id"]) or {}
                return self._send(200, _json_safe({**w, "summary": nexus.summary(w), "view": nexus.view(w),
                                                   "lines": live.get("lines", [])[-60:],
                                                   "running": bool(live.get("thread") and live["thread"].is_alive())}))
            if url.path == "/api/work":
                from .work import pipeline as work_pipeline
                live = state.get("work") or {}
                # read "is it running" before the saved state: a run that has stopped has written its final state
                running = bool(live.get("thread") and live["thread"].is_alive())
                lines = list(live.get("lines", []))[-40:]
                st = work_pipeline.status(project_dir)
                st["live"] = {"running": running, "lines": lines}
                st["demo"] = thrift.demo
                return self._send(200, _json_safe(st))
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
                s = chat_session(query.get("session", ["web"])[0])
                return self._send(200, {"messages": s.messages, "summary": s.summary})
            return self._send(404, {"error": "not found"})

        def do_POST(self):
            # the custom header stops other websites from sending requests here
            if not self._host_ok() or self.headers.get("X-Thrift") != "1":
                return self._send(403, {"error": "forbidden"})
            raw_length = self.headers.get("Content-Length")
            try:
                length = int(raw_length if raw_length is not None else 0)
            except ValueError:
                return self._send(400, {"error": "bad Content-Length"})
            if length < 0:
                return self._send(400, {"error": "bad Content-Length"})
            if length > MAX_BODY:  # refused before anything is read into memory
                self.close_connection = True
                return self._send(413, {"error": f"The request is larger than {MAX_BODY // 1048576} MB."})
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except (json.JSONDecodeError, UnicodeDecodeError):
                return self._send(400, {"error": "bad JSON"})
            if not isinstance(body, dict):
                return self._send(400, {"error": "bad JSON"})
            path = urlparse(self.path).path
            if path == "/api/ask":
                return self._ask(body)
            if path == "/api/clear":
                chat_session(body.get("session", "web")).clear()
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
            if path.startswith("/api/nexus/"):
                return self._nexus(path.rsplit("/", 1)[-1], body)
            if path.startswith("/api/work/"):
                return self._work(path.rsplit("/", 1)[-1], body)
            return self._send(404, {"error": "not found"})

        def _ask(self, body):
            files_in = body.get("files") or []
            if not isinstance(files_in, list) or len(files_in) > MAX_FILES:
                return self._send(400, {"error": f"Attach at most {MAX_FILES} files."})
            decoded = []
            for f in files_in:
                if not isinstance(f, dict) or not isinstance(f.get("data"), str) or not isinstance(f.get("name"), str):
                    return self._send(400, {"error": "Each file needs a name and its data."})
                if len(f["data"]) > MAX_FILE * 4 // 3 + 4:  # checked before decoding
                    return self._send(413, {"error": f"{Path(f['name']).name} is bigger than {MAX_FILE // 1048576} MB."})
                try:
                    data = base64.b64decode(f["data"], validate=True)
                except (ValueError, TypeError):
                    return self._send(400, {"error": f"{Path(f['name']).name} was not sent correctly (bad base64)."})
                decoded.append((Path(f["name"]).name or "file", data))
            try:
                with tempfile.TemporaryDirectory() as folder, self._paid():
                    return self._ask_in(folder, decoded, body)
            except _Busy:
                return self._busy()

        def _ask_in(self, folder, decoded, body):
            """Saves the attached files in `folder` and asks. Called with the paid-action lock held."""
            paths_in = []
            for i, (name, data) in enumerate(decoded):
                target = Path(folder) / f"{i}" / name
                target.parent.mkdir()
                target.write_bytes(data)
                paths_in.append(str(target))
            try:
                result = thrift.ask(body.get("prompt", ""), mode=body.get("mode") or None,
                                    files=paths_in,
                                    session=chat_session(body["session"]) if body.get("session") else None,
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
            folder = Path(body.get("project") or project_dir).expanduser().resolve()
            if not folder.is_dir():
                return self._send(400, {"error": f"Folder not found: {folder}"})
            root = Path(project_dir)
            inside = folder == root or root in folder.parents  # the project you opened the page for is always allowed
            if not inside and not body.get("confirm_outside"):
                return self._send(409, {"error": f"{folder} is outside the project this page was opened for "
                                                 f"({root}). Confirm to scan it anyway.", "confirm": True})
            private_inside = inside and any(p.casefold() in PRIVATE_PARTS for p in folder.relative_to(root).parts)
            if private_inside or (not inside and _sensitive(folder)):
                return self._send(400, {"error": f"{folder} looks like a system or private folder, so it isn't scanned. "
                                                 "Open the dashboard from your project folder instead."})
            try:
                with self._paid():
                    try:
                        data = run_audit(folder, do_measure=bool(body.get("measure")), on_event=lambda m: None)
                    except (BudgetExceeded, CannotEnforceBudget, SystemExit) as err:
                        return self._send(402, {"error": str(err)})
                    run_dir, previous = write_report(data)
                    state["audit"] = data
            except _Busy:
                return self._busy()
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
            try:
                # a demo run writes to the demo ledger in this thread only: a live run elsewhere is never moved
                with self._paid(ledger.DEMO_LEDGER if demo else ledger.LIVE_LEDGER), \
                        tempfile.TemporaryDirectory() as out:
                    try:
                        selection = body.get("providers")
                        if selection and not demo:
                            runner, spec = comparison(thrift, spec, selection)
                        elif not demo and body.get("example") and thrift.backend in ("openai", "codex"):
                            spec = single_example(thrift, spec)
                        report, _ = run_benchmark(spec, demo=demo, thrift=runner, max_usd=float(body.get("max_usd", 2)),
                                                  out=out, on_event=lambda m: None)
                    except (BudgetExceeded, CannotEnforceBudget, ValueError, OSError, FileError) as err:
                        return self._send(402, {"error": str(err)})
            except _Busy:
                return self._busy()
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

        def _work(self, action, body):
            """Thrift Work from the dashboard: the queue, lessons, wiki search and capability switches."""
            from .work import common as wc, executors as wx, queue as wq, retro as wr, wiki as ww
            q = wq.Queue(project_dir)
            try:
                if action == "queue-add":
                    t = q.add(str(body.get("request", "")).strip(), body.get("proof") or None,
                              authorise=bool(body.get("authorise")))
                    return self._send(200, {"ok": True, "task": t})
                if action == "queue-authorise":
                    return self._send(200, {"ok": True, "ids": q.authorise(body.get("id") or None)})
                if action in ("queue-pause", "queue-stop"):
                    q.control(action.split("-")[1])
                    return self._send(200, {"ok": True, "message": "It will stop before its next task."})
                if action in ("queue-cancel", "queue-retry", "queue-remove"):
                    getattr(q, action.split("-")[1])(str(body.get("id", "")))
                    return self._send(200, {"ok": True})
                if action == "queue-run":
                    live = state.get("work") or {}
                    if live.get("thread") and live["thread"].is_alive():
                        return self._send(409, {"error": "The queue is already running.", "busy": True})
                    if not thrift.demo and not body.get("accept_plan"):
                        return self._send(402, {"error": "The queue uses your plan through the executor you chose. "
                                                         "Tick \"I accept the use of my plan\", or open the dashboard "
                                                         "with --demo to practise.", "paid": True})
                    lines = []
                    ex = wx.DemoExecutor() if thrift.demo else wx.make(thrift.config)

                    def work():
                        try:
                            q.run(ex, thrift.config, say=lines.append)
                        except Exception as err:  # shown on the page; the queue file keeps its state
                            lines.append(f"⚠️ {err}")
                    th = threading.Thread(target=work, daemon=True)
                    state["work"] = {"thread": th, "lines": lines}
                    th.start()
                    return self._send(200, {"ok": True})
                if action == "lesson-delete":
                    wr.delete(project_dir, str(body.get("id", "")))
                    return self._send(200, {"ok": True})
                if action == "lesson-edit":
                    x = wr.edit(project_dir, str(body.get("id", "")), rule=body.get("rule"), fix=body.get("fix"))
                    return self._send(200, {"ok": True, "lesson": x})
                if action == "wiki-find":
                    found, info = ww.retrieve(project_dir, str(body.get("query", "")))
                    return self._send(200, {"sections": [{"label": a, "text": b} for a, b in found], "info": info})
                if action == "setting":
                    wc.set_enabled(str(body.get("capability", "")), bool(body.get("on")))
                    return self._send(200, {"ok": True})
            except (ValueError, wc.Disabled, wc.CommandRefused, wx.ExecutorError) as err:
                return self._send(400, {"error": str(err)})
            return self._send(404, {"error": "not found"})

        def _nexus(self, action, body):
            """Start, resume, pause or stop a Nexus run. Runs go on in the background; the page polls."""
            from . import nexus
            if action in ("pause", "stop"):
                w = nexus.load(str(body.get("id", "")))
                if not w:
                    return self._send(404, {"error": "No Nexus run with that id."})
                nexus.control(w["run_id"], action)
                return self._send(200, {"ok": True, "message": f"{w['run_id']} will {action} before its next call."})
            if action not in ("start", "resume"):
                return self._send(404, {"error": "not found"})
            if not thrift.demo and not body.get("accept_paid"):
                return self._send(402, {"error": "Nexus makes paid calls (within your limit). Tick \"I accept paid "
                                                 "calls\" or open the dashboard with --demo to practise for free.",
                                        "paid": True})
            # admission is atomic: the page's paid-action lock is taken here and handed to the worker, which
            # releases it however the run ends. Pause and stop never need it, so they can't deadlock.
            if not lock.acquire(blocking=False):
                return self._send(409, {"error": "A Nexus run or another paid action is already going from this page. "
                                                 "Wait for it, or pause it.", "busy": True})
            handed = False
            try:
                handed = self._nexus_admitted(action, body)
                return handed
            finally:
                if handed is not True:
                    lock.release()

        def _nexus_admitted(self, action, body):
            """Runs with the page lock held. Returns True only when a worker took over the lock."""
            from . import ledger, nexus
            lines = []
            mine = thrift.isolated()  # its own per-run state: a benchmark or question on this page can't change it
            try:
                if action == "start":
                    goal = str(body.get("goal") or "").strip()
                    if not goal:
                        return self._send(400, {"error": "Write the task first."})
                    checks_ = [c for c in (body.get("checks") or []) if isinstance(c, str)][:10]
                    limits = {"max_usd": float(body.get("max_usd") or nexus.LIMITS["max_usd"]),
                              "max_rounds": int(body.get("rounds") or nexus.LIMITS["max_rounds"])}
                    outside = [g for g in (body.get("with") or []) if isinstance(g, str)][:3]
                    if outside:  # each outside model counts towards the model limit, so leave room for Claude
                        limits["max_models"] = max(nexus.LIMITS["max_models"], len(outside) + 1)
                    run = nexus.Run(mine, goal, str(body.get("mode") or "auto"), limits=limits, check_names=checks_,
                                    required=checks_, requirements=str(body.get("requirements") or ""),
                                    say=lines.append, with_guests=outside)
                else:
                    w = nexus.load(str(body.get("id", "")))
                    if not w:
                        return self._send(404, {"error": "No Nexus run with that id."})
                    w["retry_unknown"] = bool(body.get("retry_unknown"))
                    if w.get("backend", "api") != thrift.backend:
                        return self._send(400, {"error": f"This run was started on the {w.get('backend', 'api')} "
                                                         "backend; resume it on the same one."})
                    run = nexus.Run(mine, w["goal"], workspace=w, say=lines.append)
            except (ValueError, TypeError) as err:
                self._send(400, {"error": str(err)})
                return False
            if action == "start":
                run.save()  # a new workspace. A resumed one is only written by start(), under the run's lock, so a
                # run still going in another window or process is never overwritten

            def work():
                try:
                    with ledger.using(mine.ledger_name):
                        run.start()
                except nexus.Busy as err:
                    lines.append(f"🔒 {err}")
                except Exception as err:  # shown on the page, never a silent failure
                    lines.append(f"❌ {type(err).__name__}: {err}")
                finally:
                    lock.release()  # however the run ends: done, paused, stopped, failed or busy
            thread = threading.Thread(target=work, daemon=True)
            state["nexus"][run.w["run_id"]] = {"thread": thread, "lines": lines}
            thread.start()  # from here the worker owns the lock
            self._send(200, {"id": run.w["run_id"]})
            return True

        def _export(self, body):
            fmt = str(body.get("format", "md"))
            if f".{fmt}" not in CONTENT_TYPES:
                return self._send(400, {"error": "unknown format"})
            if not isinstance(body.get("text", ""), str) or len(body.get("text", "")) > MAX_TEXT:
                return self._send(413, {"error": "The text to export is too large."})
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
