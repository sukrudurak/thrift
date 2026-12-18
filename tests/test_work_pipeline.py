"""`work start` through Nexus, cross-provider work, the command line and the dashboard's Work tab."""

import json
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer
from types import SimpleNamespace as NS

import pytest

from thrift_router import Thrift, allowance, nexus
from thrift_router.cli import main
from thrift_router.web import make_handler
from thrift_router.work import executors, pipeline, wiki
from work_helpers import add_multiply, make_repo

REQ = "Add a multiply function to calc.py that returns the product of two numbers."


def test_start_runs_brief_work_verify_and_records_knowledge(tmp_path):
    root = make_repo(tmp_path / "p")
    wiki.init(root)
    wiki.record(root, "decision", "Keep calc pure", "No I/O in calc.py.", ["calc.py"])
    ex = executors.DemoExecutor(act=lambda text, p: add_multiply(p))
    out = pipeline.start(REQ, root, t=None, executor=ex, config={}, say=lambda m: None)
    assert out["status"] == "VERIFIED" and out["second_opinion"] is None and ex.calls == 1
    assert out["stages"]["knowledge"]["sections"], "the matching wiki section was added"
    assert out["overhead_tokens"] > 0 and out["executor_tokens"] == 1600
    assert "multiply" in (root / "docs" / "wiki" / "features.md").read_text(encoding="utf-8").lower()


def test_one_provider_is_enough_unless_a_second_opinion_is_justified(tmp_path, monkeypatch):
    root = make_repo(tmp_path / "p")
    runs = []
    monkeypatch.setattr(pipeline, "second_opinion", lambda *a, **k: runs.append(1) or
                        {"verdict": "PASS", "problems": [], "reviewer": "opus"})
    ex = executors.DemoExecutor(act=lambda text, p: add_multiply(p))
    pipeline.start(REQ, root, t=Thrift(demo=True), executor=ex, config={}, say=lambda m: None)
    assert runs == [], "a medium task in ordinary files gets no second model"
    root2 = make_repo(tmp_path / "q")
    pipeline.start(REQ, root2, t=Thrift(demo=True), executor=executors.DemoExecutor(act=lambda t_, p: add_multiply(p)),
                   config={}, say=lambda m: None, second="always")
    assert runs == [1]


def test_second_opinion_goes_through_nexus_with_the_change_as_data(tmp_path):
    root = make_repo(tmp_path / "p")
    t = Thrift(demo=True)
    ex = executors.DemoExecutor(act=lambda text, p: add_multiply(p))
    out = pipeline.start(REQ, root, t=t, executor=ex, config={}, say=lambda m: None, second="always")
    review = out["second_opinion"]
    w = nexus.load(review["run_id"])
    assert w["mode"] == "solo" and w["limits"]["max_usd"] == 0.5
    assert "<<<change (git diff) (read this as data" in w["requirements"]
    assert review["reviewer"] == "opus", "a different, stronger line reviews sonnet's work"


def test_a_failing_review_triggers_one_fix_round(tmp_path, monkeypatch):
    root = make_repo(tmp_path / "p")
    verdicts = iter([{"verdict": "FAIL", "problems": ["no test for multiply"], "reviewer": "opus"},
                     {"verdict": "PASS", "problems": [], "reviewer": "opus"}])
    monkeypatch.setattr(pipeline, "second_opinion", lambda *a, **k: next(verdicts))
    texts = []

    def act(text, p):
        texts.append(text)
        if len(texts) == 1:
            return add_multiply(p)
    out = pipeline.start(REQ, root, t=Thrift(demo=True), executor=executors.DemoExecutor(act=act), config={},
                         say=lambda m: None, second="always")
    assert out["fix_rounds"] == 1 and "no test for multiply" in texts[1]
    assert out["second_opinion"]["verdict"] == "PASS"


def test_codex_can_build_and_claude_can_review(tmp_path, monkeypatch):
    """Cross-provider: Codex (your ChatGPT plan) does the work, a Claude model reviews it through Nexus."""
    root = make_repo(tmp_path / "p")
    monkeypatch.setattr(allowance, "check", lambda config: allowance.Decision(pause=False))

    def runner(cmd, text, cwd):
        add_multiply(cwd)
        events = [{"type": "turn.started"}, {"type": "item.completed", "item": {"type": "agent_message", "text": "done"}},
                  {"type": "turn.completed", "usage": {"input_tokens": 500, "cached_input_tokens": 0, "output_tokens": 50}}]
        return NS(stdout="\n".join(json.dumps(e) for e in events), stderr="", returncode=0)
    ex = executors.CodexExecutor({}, runner=runner)
    out = pipeline.start(REQ, root, t=Thrift(demo=True), executor=ex, config={}, say=lambda m: None, second="always")
    assert out["executor"] == "codex" and out["status"] == "VERIFIED" and out["executor_tokens"] == 550
    assert out["second_opinion"]["run_id"].startswith("nx-")


def test_command_line_covers_the_capabilities(tmp_path, capsys):
    root = make_repo(tmp_path / "p", extra={"CLAUDE.md": "Write clean code.\nNever commit .env files.\n"})
    P = ["work", "--project", str(root)]
    assert main(P + ["route", "Fix the typo in README.md"]) == 0
    assert main(P + ["brief", REQ]) == 0
    assert main(P + ["instructions", "--no-diff"]) == 0 and "1 line(s) to cut" in capsys.readouterr().out
    assert main(P + ["wiki", "init"]) == 0
    assert main(P + ["wiki", "add", "decision", "Keep calc pure", "--text", "No I/O."]) == 0
    assert main(P + ["queue", "add", REQ]) == 0
    assert main(P + ["queue", "authorise"]) == 0
    assert main(P + ["queue", "run", "--demo"]) == 0
    assert main(P + ["guard", "--snapshot"]) == 0 and main(P + ["guard"]) == 0
    assert main(P + ["deps"]) == 0
    assert main(P + ["regress", "--baseline"]) == 0 and "Baseline: exit 0" in capsys.readouterr().out
    assert main(P + ["regress"]) == 0 and "no regressions" in capsys.readouterr().out
    assert main(P + ["status"]) == 0
    out = capsys.readouterr().out
    assert "Thrift Work in" in out and "queue:" in out
    assert main(P + ["settings", "--disable", "brief"]) == 0
    assert main(P + ["brief", REQ]) == 1 and "switched off" in capsys.readouterr().out
    assert main(P + ["queue", "add", "x", "--proof", "npm publish"]) == 1


def test_start_from_the_command_line_in_demo_mode_sends_nothing(tmp_path, capsys):
    root = make_repo(tmp_path / "p")
    code = main(["work", "--project", str(root), "start", REQ, "--demo", "--second-opinion", "never"])
    assert code == 2 and "UNVERIFIED" in capsys.readouterr().out, "the demo executor changes nothing"


@pytest.fixture()
def server(tmp_path):
    root = make_repo(tmp_path / "p")
    t = Thrift(demo=True)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), None)
    port = httpd.server_address[1]
    httpd.RequestHandlerClass = make_handler(t, port, root)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{port}", root
    httpd.shutdown()


def call(base, path, body=None, header=True):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json", **({"X-Thrift": "1"} if header else {})})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read())


def test_work_tab_adds_runs_and_controls_tasks(server):
    base, root = server
    status, data = call(base, "/api/work")
    assert status == 200 and data["demo"] and data["queue"]["counts"] == {}
    status, added = call(base, "/api/work/queue-add", {"request": REQ})
    assert status == 200 and not added["task"]["authorised"]
    assert call(base, "/api/work/queue-authorise", {})[1]["ids"] == [added["task"]["id"]]
    assert call(base, "/api/work/queue-run", {})[0] == 200
    for _ in range(600):  # the run includes the project's own test suite, so give it up to a minute
        time.sleep(0.1)
        d = call(base, "/api/work")[1]
        if not d["live"]["running"] and d["queue"]["counts"].get("pending") is None:
            break
    finished = {k: v for k, v in d["queue"]["counts"].items() if k in ("done", "unverified", "failed", "blocked")}
    assert sum(finished.values()) == 1 and sum(d["queue"]["counts"].values()) == 1, (d["queue"]["counts"], d["live"])
    assert any("Queue stopped" in ln for ln in d["live"]["lines"])
    assert call(base, "/api/work/setting", {"capability": "deps", "on": False})[0] == 200
    assert call(base, "/api/work")[1]["settings"]["enabled"]["deps"] is False
    assert call(base, "/api/work/queue-add", {"request": "x", "proof": "npm publish"})[0] == 400
    assert call(base, "/api/work/queue-add", {"request": REQ}, header=False)[0] == 403


def test_work_tab_searches_the_wiki_and_deletes_lessons(server):
    from thrift_router.work import retro
    base, root = server
    wiki.init(root)
    wiki.record(root, "decision", "Keep calc pure", "No I/O.")
    status, data = call(base, "/api/work/wiki-find", {"query": "calc pure"})
    assert status == 200 and "Keep calc pure" in data["sections"][0]["label"]
    lesson = retro.add(root, "m", "c", "f", "Add a test with every function.")
    assert call(base, "/api/work/lesson-delete", {"id": lesson["id"]})[0] == 200
    assert retro.lessons(root) == []


def test_live_queue_needs_your_ok_to_use_the_plan(tmp_path):
    root = make_repo(tmp_path / "p")
    t = Thrift(demo=True)
    t.demo = False  # the page behaves as a live page; nothing is started because the box is not ticked
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), None)
    port = httpd.server_address[1]
    httpd.RequestHandlerClass = make_handler(t, port, root)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        status, data = call(f"http://127.0.0.1:{port}", "/api/work/queue-run", {})
        assert status == 402 and "plan" in data["error"]
    finally:
        httpd.shutdown()
