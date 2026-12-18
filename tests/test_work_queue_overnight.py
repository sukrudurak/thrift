"""Thrift Persistent (the queue), Thrift Overnight and the executors. Simulated executors only."""

import json
import threading
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from thrift_router import allowance, ledger, nexus
from thrift_router.work import common, executors, overnight, queue, retro, wiki
from work_helpers import add_multiply, git, make_repo


def _ex(act=None, usage=None):
    return executors.DemoExecutor(act=act, usage=usage)


def test_queue_works_through_authorised_tasks_and_only_verified_counts_as_done(tmp_path):
    root = make_repo(tmp_path / "p")
    wiki.init(root)
    q = queue.Queue(root)
    t1 = q.add("Add a multiply function to calc.py that returns the product.", authorise=True)
    t2 = q.add("Add a power function to calc.py.")
    out = q.run(_ex(lambda text, p: add_multiply(p)), config={}, say=lambda m: None)
    tasks = {t["id"]: t for t in q.load()["tasks"]}
    assert tasks[t1["id"]]["status"] == "done" and tasks[t1["id"]]["verify"]["status"] == "VERIFIED"
    assert tasks[t2["id"]]["status"] == "pending", "not authorised, so never started"
    assert "wait for your authorisation" in out["stopped"]
    assert "multiply" in (root / "docs" / "wiki" / "features.md").read_text(encoding="utf-8").lower()
    assert tasks[t1["id"]]["checkpoints"][0]["head"]


def test_a_failed_task_is_retried_with_the_report_then_stops(tmp_path):
    root = make_repo(tmp_path / "p")
    q = queue.Queue(root)
    seen = []

    def act(text, p):
        seen.append(text)
        if len(seen) == 2:
            return add_multiply(p)
        (Path(p) / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    t = q.add("Add a multiply function to calc.py that returns the product.", authorise=True)
    q.run(_ex(act), config={}, say=lambda m: None)
    task = q.task(t["id"])
    assert task["attempts"] == 2 and "previous attempt's verification" in seen[1]


def test_the_same_failure_twice_blocks_the_task_instead_of_looping(tmp_path):
    root = make_repo(tmp_path / "p")
    q = queue.Queue(root)

    def broken(text, p):
        (Path(p) / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    t = q.add("Fix calc.py so add works.", authorise=True)
    q.run(_ex(broken), config={"work": {"queue": {"max_attempts": 5}}}, say=lambda m: None)
    task = q.task(t["id"])
    assert task["status"] == "blocked" and task["attempts"] == 2
    assert "same failure repeated" in task["failures"][-1]["why"]
    assert retro.observations(root)[0]["count"] == 2, "noted for Thrift Retro"


def test_limits_stop_the_queue(tmp_path):
    root = make_repo(tmp_path / "p")
    q = queue.Queue(root)
    for i in range(3):
        q.add(f"Task {i} for calc.py", authorise=True)
    out = q.run(_ex(usage={"input_tokens": 600_000, "output_tokens": 0}),
                config={"work": {"queue": {"max_plan_tokens": 1_000_000}}}, say=lambda m: None)
    assert "plan token limit" in out["stopped"] and out["tasks"] == 2
    out = q.run(_ex(), config={}, say=lambda m: None, max_tasks=1)
    assert "1 task(s) per run" in out["stopped"]
    q.add("One more task for calc.py", authorise=True)
    clock = iter([0, 10_000, 10_000, 10_000, 10_000])
    out = q.run(_ex(), config={"work": {"queue": {"max_minutes": 1}}}, say=lambda m: None, now=lambda: next(clock))
    assert "time limit" in out["stopped"]


def test_pause_and_cancel_are_respected(tmp_path):
    root = make_repo(tmp_path / "p")
    q = queue.Queue(root)
    q.add("First task for calc.py", authorise=True)
    t2 = q.add("Second task for calc.py", authorise=True)

    def act(text, p):
        q.control("pause")
        q.cancel(t2["id"])
    out = q.run(_ex(act), config={}, say=lambda m: None)
    assert out["stopped"] == "pause requested" and out["tasks"] == 1
    assert q.task(t2["id"])["status"] == "cancelled"
    q.retry(t2["id"])
    assert q.task(t2["id"])["status"] == "pending"


def test_dependencies_wait_for_the_earlier_task(tmp_path):
    root = make_repo(tmp_path / "p")
    q = queue.Queue(root)
    t1 = q.add("Add a multiply function to calc.py that returns the product.", authorise=True)
    q.add("Add a test for multiply", after=[t1["id"]], authorise=True)
    order = []

    def act(text, p):
        order.append(text.splitlines()[1])
        if "multiply function" in text:
            return add_multiply(p)
    q.run(_ex(act), config={}, say=lambda m: None)
    assert "multiply function" in order[0]
    with pytest.raises(ValueError):
        q.add("x", after=["t-nope"])


def test_an_interrupted_task_is_picked_up_again(tmp_path):
    root = make_repo(tmp_path / "p")
    q = queue.Queue(root)
    t = q.add("Add a multiply function to calc.py that returns the product.", authorise=True)
    q._set(t["id"], status="running", attempts=1)  # a crash left it running
    q.run(_ex(lambda text, p: add_multiply(p)), config={}, say=lambda m: None)
    assert q.task(t["id"])["status"] == "done" and q.task(t["id"])["attempts"] == 2


def test_only_one_process_runs_a_queue_and_tasks_added_meanwhile_are_kept(tmp_path):
    root = make_repo(tmp_path / "p")
    q = queue.Queue(root)
    q.add("Add a multiply function to calc.py that returns the product.", authorise=True)
    started, release = threading.Event(), threading.Event()

    def act(text, p):
        started.set()
        release.wait(10)
        return add_multiply(p)
    th = threading.Thread(target=lambda: q.run(_ex(act), config={}, say=lambda m: None))
    th.start()
    started.wait(10)
    with pytest.raises(nexus.Busy):
        queue.Queue(root).run(_ex(), config={}, say=lambda m: None)
    extra = queue.Queue(root).add("Added while it runs")
    release.set()
    th.join(20)
    assert any(t["id"] == extra["id"] for t in q.load()["tasks"])


def test_subscription_saver_pauses_the_queue_before_a_task_is_sent(tmp_path, monkeypatch):
    root = make_repo(tmp_path / "p")
    q = queue.Queue(root)
    t = q.add("Task for calc.py", authorise=True)
    monkeypatch.setattr(allowance, "check", lambda config: allowance.Decision(pause=True, reasons=["keep 25%"]))
    calls = []
    ex = executors.ClaudeCodeExecutor({}, runner=lambda *a: calls.append(a))
    out = q.run(ex, config={}, say=lambda m: None)
    assert "Subscription Saver" in out["stopped"] and calls == []
    assert q.task(t["id"])["status"] == "pending"


def test_claude_code_executor_can_only_read_and_edit_and_records_usage(tmp_path, monkeypatch):
    monkeypatch.setattr(allowance, "check", lambda config: allowance.Decision(pause=False))
    seen = {}

    def runner(cmd, text, cwd):
        seen["cmd"] = cmd
        return NS(stdout=json.dumps({"result": "done", "usage": {"input_tokens": 900, "output_tokens": 100}}),
                  stderr="", returncode=0)
    ex = executors.ClaudeCodeExecutor({}, runner=runner)
    r = ex.run("brief", tmp_path, "haiku", "low", op_id="op-x")
    cmd = " ".join(seen["cmd"])
    assert "--allowedTools Read,Edit,Write,Glob,Grep" in cmd and "Bash" in cmd.split("--disallowedTools")[1]
    assert "--model haiku" in cmd and "--effort low" in cmd
    assert r["ok"] and r["usage"]["input_tokens"] == 900
    call = [e for e in ledger.read_all() if e.get("kind") == "call"][-1]
    assert call["backend"] == "claude-code" and call["cost_usd"] == 0.0 and call["input_tokens"] == 900


def test_executor_failures_are_recorded_honestly(tmp_path, monkeypatch):
    monkeypatch.setattr(allowance, "check", lambda config: allowance.Decision(pause=False))
    lost = executors.ClaudeCodeExecutor({}, runner=lambda *a: NS(stdout="", stderr="connection reset", returncode=1))
    r = lost.run("brief", tmp_path)
    assert not r["ok"] and r["unknown"] and r["usage"] is None
    assert [e for e in ledger.read_all() if e.get("kind") == "call"][-1]["usage_unknown"] is True
    before = executors.ClaudeCodeExecutor({}, runner=lambda *a: NS(stdout="", stderr="Not logged in", returncode=1))
    r2 = before.run("brief", tmp_path)
    assert not r2["ok"] and not r2["unknown"]
    assert any(e.get("kind") == "token_release" for e in ledger.read_all())


def test_todays_token_cap_stops_a_run_before_it_starts(tmp_path, monkeypatch):
    monkeypatch.setattr(allowance, "check", lambda config: allowance.Decision(pause=False))
    ex = executors.ClaudeCodeExecutor({"subscription": {"max_tokens_per_day": 1000}}, runner=lambda *a: 1 / 0)
    with pytest.raises(executors.Paused, match="token cap"):
        ex.run("brief", tmp_path, hold=5000)


def test_codex_is_never_chosen_unless_you_turned_it_on():
    with pytest.raises(executors.ExecutorError, match="Codex is off"):
        executors.make({}, "codex")
    assert set(executors.available({})) == {"claude-code", "codex", "command", "api"}


def _bench_repo(tmp_path):
    root = make_repo(tmp_path / "o", with_tests=False, extra={"algo.py": "N = 50\n",
                                                               "bench.py": "import algo\nprint('score:', algo.N)\n"})
    return root


def _step(changes):
    state = {"n": 0}

    def act(text, project):
        state["n"] += 1
        return changes[min(state["n"], len(changes)) - 1](Path(project))
    return act


def _set(v):
    def f(p):
        (p / "algo.py").write_text(f"N = {v}\n", encoding="utf-8")
        return f"set N to {v}"
    return f


def test_overnight_keeps_improvements_reverts_the_rest_and_protects_the_judge(tmp_path):
    root = _bench_repo(tmp_path)
    (root / "notes.txt").write_text("mine\n", encoding="utf-8")

    def cheat(p):
        with (p / "bench.py").open("a", encoding="utf-8") as f:
            f.write("# cheat\n")
        return "edit the judge"

    def outside(p):
        (p / "other.py").write_text("x = 1\n", encoding="utf-8")
        return "outside"
    act = _step([_set(43), cheat, outside, _set(60), _set(36)])
    o = overnight.Overnight(root, "python bench.py", "lower", ["algo.py"], name="score", tag="t1",
                            config={"work": {"overnight": {"max_tries": 5}}}, executor=_ex(act), say=lambda m: None)
    r = o.run()
    assert r["baseline"] == 50 and r["best"] == 36 and r["counts"] == {"keep": 3, "discard": 3}
    assert git(root, "rev-parse", "--abbrev-ref", "HEAD").strip() == r["back_on"]
    assert len(git(root, "log", "--oneline", "thrift-overnight/t1").splitlines()) == 3
    assert (root / "notes.txt").read_text(encoding="utf-8") == "mine\n", "your untracked file is untouched"
    assert not (root / "other.py").exists() and "cheat" not in (root / "bench.py").read_text(encoding="utf-8")
    assert (o.dir / "report.md").exists() and "results.tsv" not in git(root, "status", "--porcelain")


def test_overnight_refuses_a_dirty_tree_an_existing_branch_and_a_failing_baseline(tmp_path):
    root = _bench_repo(tmp_path)
    (root / "algo.py").write_text("N = 1\n", encoding="utf-8")
    with pytest.raises(overnight.Refused, match="uncommitted"):
        overnight.Overnight(root, "python bench.py", "lower", ["algo.py"], tag="a", config={},
                            executor=_ex(), say=lambda m: None).run()
    git(root, "checkout", "--", "algo.py")
    git(root, "branch", "thrift-overnight/b")
    with pytest.raises(overnight.Refused, match="already exists"):
        overnight.Overnight(root, "python bench.py", "lower", ["algo.py"], tag="b", config={},
                            executor=_ex(), say=lambda m: None).run()
    (root / "bench.py").write_text("raise SystemExit(3)\n", encoding="utf-8")
    git(root, "commit", "-qam", "broken bench")
    r = overnight.Overnight(root, "python bench.py", "lower", ["algo.py"], tag="c", config={}, executor=_ex(),
                            say=lambda m: None).run()
    assert "baseline" in r["stopped"] and r["best"] is None


def test_overnight_stops_when_out_of_ideas_or_asked(tmp_path):
    root = _bench_repo(tmp_path)
    r = overnight.Overnight(root, "python bench.py", "lower", ["algo.py"], tag="idle", config={}, executor=_ex(),
                            say=lambda m: None).run()
    assert "out of ideas" in r["stopped"] and r["tries"] == 3
    overnight.stop(root)
    o = overnight.Overnight(root, "python bench.py", "lower", ["algo.py"], tag="stopme", config={},
                            executor=_ex(_step([_set(1)])), say=lambda m: None)
    o.control_file.write_text("stop", encoding="utf-8")
    real_prepare = o.prepare

    def prepare():
        real_prepare()
        o.control_file.write_text("stop", encoding="utf-8")
    o.prepare = prepare
    assert o.run()["stopped"] == "stop requested"


def test_overnight_needs_a_safe_metric_command(tmp_path):
    root = _bench_repo(tmp_path)
    with pytest.raises(common.CommandRefused):
        overnight.Overnight(root, "python bench.py && git push", "lower", ["algo.py"], config={})
