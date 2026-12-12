"""Acceptance criteria 1-4 and 9: budgets, concurrency, batches, totals and old ledgers."""

import multiprocessing
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from conftest import (ApiErrorClient, CountingClient, LostResponseClient, SlowClient, entries,
                      write_legacy_ledger)
from thrift_router import BudgetExceeded, CannotEnforceBudget, Thrift, ledger
from thrift_router.benchmark import example_path, load_spec, run_benchmark

TINY = {"budget": {"daily_usd": 0.00001, "monthly_usd": 50, "strict": True}}


def paid_calls():
    return [e for e in entries("call") if e.get("cost_usd") is None or e["cost_usd"] > 0]


# ---------------------------------------------------------------- 1. an exhausted strict budget blocks every paid path

def test_exhausted_budget_blocks_every_paid_path(tmp_path, data_dir):
    write_legacy_ledger(data_dir, cost=1.0)  # today's spending is already over the limit
    client = CountingClient()
    t = Thrift(client=client, config={"budget": {"daily_usd": 0.5, "monthly_usd": 50}})

    with pytest.raises(BudgetExceeded):
        t.ask("What is DNS?")
    with pytest.raises(BudgetExceeded):
        t.ask("What is DNS?", mode="write", session="s")
    with pytest.raises(BudgetExceeded):
        t.batch_submit(["one", "two"])
    report, _ = run_benchmark(load_spec(example_path("invoices")), thrift=t, max_usd=5,
                              out=tmp_path / "b", on_event=lambda m: None)
    assert report["stopped"] and "budget" in report["stopped"].lower()
    assert client.creates == 0, "no paid call may be dispatched"


@pytest.mark.skipif(os.name == "nt", reason="the fake 'claude' command is a script that Windows can't run directly")
def test_budget_blocks_audit_measurement_on_api_key(tmp_path, data_dir, monkeypatch):
    """The audit's Claude Code test calls are refused before they run when the strict budget is used up."""
    write_legacy_ledger(data_dir, cost=10.0)
    (data_dir / "config.json").write_text('{"budget": {"daily_usd": 1, "monthly_usd": 50}}')
    fake = tmp_path / "bin"
    fake.mkdir()
    marker = tmp_path / "called"
    (fake / "claude").write_text(f"""#!{sys.executable}
import sys
if "--help" in sys.argv: print("  --output-format x\\n  --max-budget-usd x\\n  --system-prompt x"); sys.exit()
if "--version" in sys.argv: print("2.1.339"); sys.exit()
open({str(marker)!r}, "a").write("x")
print('{{"usage": {{"input_tokens": 5}}, "total_cost_usd": 0.01}}')
""")
    (fake / "claude").chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-used")
    project = tmp_path / "proj"
    project.mkdir()
    from thrift_router.audit.report import run_audit
    with pytest.raises(BudgetExceeded):
        run_audit(project, on_event=lambda m: None)
    assert not marker.exists(), "the Claude Code test call must not run"


def test_per_request_limit_is_strict():
    client = CountingClient()
    t = Thrift(client=client)
    with pytest.raises(BudgetExceeded):
        t.ask("hello", mode="write", max_usd=0.000001)
    assert client.creates == 0


# ---------------------------------------------------------------- 2. two simultaneous requests can't share the allowance

def _limit_for_one_request():
    # a 'write' request reserves about 8,000 Sonnet output tokens (~$0.08) plus a little input
    return {"budget": {"daily_usd": 0.12, "monthly_usd": 50, "strict": True}}


def test_two_threads_cannot_spend_the_same_allowance():
    t = Thrift(client=SlowClient(0.5), config=_limit_for_one_request())
    outcomes = []

    def run():
        try:
            t.ask("Write a haiku about tea", mode="write", use_learning=False)
            outcomes.append("ok")
        except BudgetExceeded:
            outcomes.append("blocked")

    threads = [threading.Thread(target=run) for _ in range(2)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert sorted(outcomes) == ["blocked", "ok"]
    peak = max(e["amount_usd"] for e in entries("reserve"))
    assert peak <= 0.12


def _child(home, queue, barrier):
    os.environ["THRIFT_HOME"] = home
    from thrift_router import paths as p
    p.set_data_dir(home)
    import sys as _s
    _s.path.insert(0, str(Path(__file__).parent))
    from conftest import SlowClient as Slow
    from thrift_router import BudgetExceeded as BE, Thrift as T
    t = T(client=Slow(2.0), config=_limit_for_one_request())
    barrier.wait(60)  # both processes start the request at the same moment
    try:
        t.ask("Write a poem", mode="write", use_learning=False)
        queue.put("ok")
    except BE:
        queue.put("blocked")


def test_two_processes_cannot_spend_the_same_allowance(data_dir):
    ctx = multiprocessing.get_context("spawn")
    queue, barrier = ctx.Queue(), ctx.Barrier(2)
    procs = [ctx.Process(target=_child, args=(str(data_dir), queue, barrier)) for _ in range(2)]
    for p in procs:
        p.start()
    for p in procs:
        p.join(120)
    assert sorted(queue.get(timeout=10) for _ in procs) == ["blocked", "ok"]


# ---------------------------------------------------------------- 3. collecting a batch twice records one charge per item

def test_batch_collected_twice_is_recorded_once(tmp_path):
    t = Thrift(demo=True)
    batch_id = t.batch_submit(["What is DNS?", "What is TCP?", "What is UDP?"])
    first = t.batch_collect(batch_id, tmp_path / "out")
    second = t.batch_collect(batch_id, tmp_path / "out")
    calls = [e for e in entries("call") if e.get("batch_id") == batch_id]
    assert len(calls) == 3
    assert all(r["newly_recorded"] for r in first) and not any(r["newly_recorded"] for r in second)
    reservation = [e for e in entries("reserve") if e["op_id"] == calls[0]["op_id"]]
    settles = [e for e in entries("settle") if e["res_id"] == reservation[0]["res_id"]]
    assert len(settles) == 1 and settles[0]["status"] == "released"
    assert abs(ledger.spend_summary()["today"] - sum(c["cost_usd"] for c in calls)) < 1e-9


# ---------------------------------------------------------------- 4. a request total reconciles to all its paid calls

def test_request_total_includes_sorting_retries_escalation_and_memory():
    t = Thrift(demo=True, config={"memory": {"keep_recent_messages": 2, "summarise_after_chars": 10}})
    t.ask("first question", session="chat")
    r = t.ask("a hard bug in my loop", session="chat", use_learning=False)
    calls = [e for e in entries("call") if e.get("op_id") == r.op_id]
    roles = {c["role"] for c in calls}
    assert {"receptionist", "answer", "memory"} <= roles
    assert roles & {"retry", "failed"}, "this request retried or moved up"
    assert r.cost_complete
    assert abs(r.cost_usd - sum(c["cost_usd"] for c in calls)) < 1e-9
    assert sum(v["calls"] for v in r.cost_breakdown.values()) == len(calls)


def test_lost_response_is_unknown_and_still_counted():
    t = Thrift(client=LostResponseClient())
    with pytest.raises(TimeoutError):
        t.ask("hello", mode="write")
    call = entries("call")[-1]
    assert call["cost_usd"] is None and "lost" in call["cost_source"]
    reserved = [e for e in entries("reserve")][-1]["amount_usd"]
    assert ledger.spend_summary()["today"] >= reserved > 0, "a lost response must not look free"


def test_api_error_releases_the_reservation():
    t = Thrift(client=ApiErrorClient())
    with pytest.raises(RuntimeError):
        t.ask("hello", mode="write")
    assert ledger.spend_summary()["today"] == 0


# ---------------------------------------------------------------- 9. old ledgers stay readable and published CLI examples work

def test_old_ledger_is_readable(data_dir):
    total = write_legacy_ledger(data_dir, cost=0.02)
    from thrift_router import paths
    cfg = paths.load_config()
    data = ledger.report_data(cfg["prices_usd_per_million_tokens"], cfg["budget"])
    assert abs(data["total_cost"] - total) < 1e-9
    assert abs(ledger.spend_summary()["today"] - total) < 1e-9
    assert "THRIFT REPORT" in ledger.build_report(cfg["prices_usd_per_million_tokens"], cfg["budget"])
    t = Thrift(demo=False, client=CountingClient())
    t.ask("hello")  # new entries are appended next to the old ones
    assert len(entries("call")) > 2


CLI_EXAMPLES = [
    ["--demo", "What is recursion?"],
    ["--demo", "-m", "code", "a function"],
    ["--report"],
    ["benchmark", "--example", "invoices", "--demo", "--out", "{tmp}/bench"],
    ["benchmark", "--example", "invoices-hard", "--demo", "--out", "{tmp}/bench2"],
    ["audit", "{tmp}", "--no-measure"],
    ["--init-config"],
]


@pytest.mark.parametrize("args", CLI_EXAMPLES, ids=lambda a: " ".join(a)[:40])
def test_published_cli_examples_run(args, tmp_path, data_dir):
    cmd = [sys.executable, "-m", "thrift_router"] + [a.replace("{tmp}", str(tmp_path)) for a in args]
    done = subprocess.run(cmd, capture_output=True, text=True, timeout=120, encoding="utf-8", errors="replace",
                          env={**os.environ, "THRIFT_HOME": str(data_dir), "PYTHONIOENCODING": "cp1252"})
    assert done.returncode == 0, done.stderr[-2000:]


def test_a_settled_reservation_is_not_counted_on_top_of_the_real_cost():
    """Found in the first live trial: settle entries carry only the reservation id, so an
    operation's committed money counted every settled reservation again."""
    from thrift_router import Thrift, ledger
    from thrift_router.demo_client import DemoClient
    t = Thrift(client=DemoClient(), demo=True)
    op = t._start_op("test", cap_usd=1.0)
    t._call(op, t._chosen_rung("haiku"), 4000, "s", [{"role": "user", "content": "hello"}], "r", 1, "t")
    t._call(op, t._chosen_rung("sonnet"), 4000, "s", [{"role": "user", "content": "hello"}], "r", 1, "t")
    real = sum(c["cost_usd"] for c in op.calls)
    reserved = sum(e["amount_usd"] for e in ledger.read_all() if e.get("kind") == "reserve")
    assert reserved > real * 2                       # the bounds were much larger than the real cost
    assert ledger.op_committed(op.op_id) == pytest.approx(real)
