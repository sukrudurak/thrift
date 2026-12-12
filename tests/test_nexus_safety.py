"""Nexus stabilisation (ChatGPT review H01-H03, M01-M09): no repeated paid calls, honest limits. No paid calls."""

import json
import multiprocessing
import os
import sys
import time

import pytest

from thrift_router import Thrift, ledger, nexus, paths
from thrift_router.demo_client import DemoClient

sys.path.insert(0, os.path.dirname(__file__))
from test_nexus import BAD, GOOD, Refused, go, make, quiet  # noqa: E402


class Lost(Exception):
    """A timeout or dropped connection: no status code, so the provider may have charged."""


def calls_for(run):
    return [e for e in ledger.read_all() if e.get("kind") == "call" and e.get("op_id") in run["op_ids"]]


# ---------------------------------------------------------------- H01 unknown outcomes are never repeated

@pytest.mark.parametrize("err", [TimeoutError("read timed out"), ConnectionResetError("reset"), Lost("no response")])
def test_an_unknown_outcome_pauses_and_is_not_sent_to_another_model(err):
    t, c = make(lambda line, p: err if line == "sonnet" else GOOD)
    w = go(t, "recovery")
    assert w["status"] == "paused" and "--retry-unknown" in w["stop_reason"]
    assert [ln for ln, _ in c.seen] == ["sonnet"]                      # nothing sent to another model
    assert w["tasks"][0]["status"] == "outcome_unknown"
    lost = [e for e in calls_for(w) if e.get("outcome") == "lost"]
    assert lost and w["spent_usd"] >= lost[0]["reserved_usd"] > 0     # the reservation stays counted


def test_retrying_an_unknown_outcome_needs_permission_and_keeps_the_first_reservation():
    state = {"n": 0}

    def rule(line, p):
        state["n"] += 1
        return TimeoutError("timed out") if state["n"] == 1 else GOOD
    t, c = make(rule)
    w = go(t, "solo")
    held = w["spent_usd"]
    w2 = nexus.resume(t, w["run_id"], say=quiet)
    assert w2["status"] == "paused" and len(c.seen) == 1               # no permission: nothing sent
    w3 = nexus.resume(t, w["run_id"], retry_unknown=True, say=quiet)
    assert w3["status"] == "done" and len(c.seen) == 2
    assert w3["spent_usd"] >= held                                     # the unknown first attempt is still counted


def test_a_run_that_used_allowance_then_failed_is_not_repeated():
    class ChargedError(Exception):
        usage = {"input_tokens": 10, "output_tokens": 5}

    t, c = make(lambda line, p: ChargedError("bad reply"), backend=None)
    t.backend = "claude-code"
    t.client.timeout = 300
    w = go(t, "recovery")
    assert w["status"] == "failed" and w["tasks"][0]["status"] == "failed_charged" and len(c.seen) == 1


# ---------------------------------------------------------------- H02 resume never gets a fresh allowance

def test_resume_counts_every_earlier_attempt_from_the_ledger():
    state = {"n": 0}

    def rule(line, p):
        state["n"] += 1
        return TimeoutError("lost") if state["n"] == 1 else GOOD
    t, c = make(rule)
    w = go(t, "solo", limits={"max_usd": 1.0})
    first = nexus.ledger_spend(w["op_ids"])
    assert first > 0
    for _ in range(3):  # several resumes without permission change nothing and spend nothing
        nexus.resume(t, w["run_id"], say=quiet)
    assert nexus.ledger_spend(nexus.load(w["run_id"])["op_ids"]) == first
    ops = [e for e in ledger.read_all() if e.get("kind") == "op" and e.get("run_id") == w["run_id"]]
    caps = [e for e in ledger.read_all() if e.get("kind") == "reserve" and e.get("op_id") in {o["op_id"] for o in ops}]
    assert len(caps) == 1


def test_a_resumed_run_has_only_what_is_left_of_its_limit():
    from test_nexus import one_call_limit
    t, c = make(lambda line, p: "1. plan" if "numbered plan" in p else GOOD)
    cap = one_call_limit(t)
    w = go(t, "relay", limits={"max_usd": cap, "models": ["sonnet", "haiku"]})
    assert w["status"] == "paused"
    spent = nexus.ledger_spend(w["op_ids"])
    w2 = nexus.resume(t, w["run_id"], say=quiet)
    assert w2["status"] == "paused" and nexus.ledger_spend(w2["op_ids"]) <= cap + 1e-9
    assert nexus.ledger_spend(w2["op_ids"]) == spent  # no fresh $0.05


# ---------------------------------------------------------------- H03 one process per workspace

def _resume_in_process(home, run_id, out):
    paths.set_data_dir(home)
    os.environ["THRIFT_HOME"] = str(home)
    from conftest import SlowClient
    t = Thrift(client=SlowClient(delay=2.0), demo=True)
    try:
        w = nexus.resume(t, run_id, say=lambda *_: None)
        out.put(w["status"])
    except nexus.Busy:
        out.put("busy")


def test_two_processes_cannot_run_the_same_workspace(data_dir):
    t = Thrift(client=DemoClient(), demo=True)
    run = nexus.Run(t, "Write a Python function that adds two numbers", "solo", check_names=["has_code"], say=quiet)
    run.save()
    ctx = multiprocessing.get_context("spawn")
    out = ctx.Queue()
    procs = [ctx.Process(target=_resume_in_process, args=(data_dir, run.w["run_id"], out)) for _ in range(2)]
    for p in procs:
        p.start()
    for p in procs:
        p.join(60)
    results = sorted(out.get(timeout=5) for _ in procs)
    assert set(results) <= {"busy", "done"} and "done" in results  # the second either waits out or finds it done
    sent = [e for e in ledger.read_all() if e.get("kind") == "call"]
    assert len(sent) == 1                                           # the task was sent exactly once


def test_a_lock_file_left_behind_by_an_ended_process_does_not_block(data_dir):
    t, c = make(lambda line, p: GOOD)
    run = nexus.Run(t, "task", "solo", say=quiet)
    run.save()
    nexus._lock_path(run.w["run_id"]).write_text("")   # left behind, but no process holds it
    paths.atomic_write_text(run.dir / "run.owner", json.dumps({"pid": 999999}))
    w = nexus.resume(t, run.w["run_id"], say=quiet)
    assert w["status"] == "done"


def _hold(home, run_id, seconds, ready):
    paths.set_data_dir(home)
    held = nexus.acquire(run_id)  # noqa: F841  (kept open, as a running Nexus keeps it)
    ready.set()
    time.sleep(seconds)          # a long provider call: no saves, no heartbeat


def _contend(home, run_id, start, out):
    paths.set_data_dir(home)
    start.wait(30)
    try:
        held = nexus.acquire(run_id)  # noqa: F841
        out.put("got it")
        time.sleep(1.5)           # keep it while the others try
    except nexus.Busy:
        out.put("busy")


def test_a_live_holder_keeps_the_lock_however_long_it_runs_and_only_one_takes_over_after(data_dir):
    t, _ = make(lambda line, p: GOOD)
    run = nexus.Run(t, "task", "solo", say=quiet)
    run.save()
    rid = run.w["run_id"]
    ctx = multiprocessing.get_context("spawn")
    ready = ctx.Event()
    holder = ctx.Process(target=_hold, args=(data_dir, rid, 60, ready))
    holder.start()
    assert ready.wait(30)
    with pytest.raises(nexus.Busy):        # no lease to expire: a live process is never displaced
        nexus.acquire(rid)
    assert nexus.lock_holder(rid)["pid"] == holder.pid
    holder.terminate()                     # the process ends (a crash): the system frees the lock
    holder.join(30)
    start, out = ctx.Event(), ctx.Queue()
    procs = [ctx.Process(target=_contend, args=(data_dir, rid, start, out)) for _ in range(4)]
    for p in procs:
        p.start()
    time.sleep(1.0)
    start.set()                            # four processes try to take it over at the same moment
    for p in procs:
        p.join(60)
    results = sorted(out.get(timeout=5) for _ in procs)
    assert results.count("got it") == 1 and results.count("busy") == 3


def test_a_resume_from_0_24_keeps_what_was_already_spent():
    t, c = make(lambda line, p: GOOD)
    run = nexus.Run(t, "task", "solo", limits={"max_usd": 1.0}, say=quiet)
    legacy = {k: v for k, v in run.w.items() if k not in ("op_ids", "models_attempted")}
    legacy.update({"spent_usd": 0.999, "status": "paused"})          # $0.999 of $1 spent before upgrading
    paths.atomic_write_text(run.dir / "workspace.json", json.dumps(legacy))
    w = nexus.resume(t, run.w["run_id"], say=quiet)
    assert w["status"] == "paused" and "limited to" in w["stop_reason"] and c.seen == []
    for _ in range(2):                                                # resuming again never resets it
        w = nexus.resume(t, run.w["run_id"], say=quiet)
        assert w["spent_usd"] >= 0.999 and c.seen == []


def test_a_resume_from_0_24_finds_its_earlier_calls_in_the_ledger():
    t, c = make(lambda line, p: GOOD)
    op = t._start_op("nexus", cap_usd=1.0, run_id="nx-0123456789", mode="solo")   # what 0.24.0 wrote
    ledger.write({"kind": "reserve", "res_id": "res_x", "op_id": op.op_id, "amount_usd": 0.7, "basis": "t"})
    ledger.write({"kind": "settle", "res_id": "res_x", "status": "unknown"})
    assert nexus.legacy_op_ids("nx-0123456789") == [op.op_id]
    run = nexus.Run(t, "task", "solo", limits={"max_usd": 1.0}, run_id="nx-0123456789", say=quiet)
    legacy = {k: v for k, v in run.w.items() if k not in ("op_ids", "models_attempted")}
    legacy.update({"spent_usd": 0.0, "status": "paused"})
    paths.atomic_write_text(run.dir / "workspace.json", json.dumps(legacy))
    w = nexus.load("nx-0123456789")
    r = nexus.Run(t, w["goal"], workspace=w, say=quiet)
    assert r.spent() >= 0.7


def test_pause_still_works_while_another_process_holds_the_lock():
    t, c = make(lambda line, p: GOOD)
    run = nexus.Run(t, "task", "solo", say=quiet)
    run.save()
    me = nexus.acquire(run.w["run_id"])
    nexus.control(run.w["run_id"], "pause")
    assert (run.dir / "control").read_text() == "pause"
    with pytest.raises(nexus.Busy):
        nexus.resume(t, run.w["run_id"], say=quiet)
    nexus.release(run.w["run_id"], me)


# ---------------------------------------------------------------- M01 no escalation without evidence

def test_auto_without_checks_uses_one_model_and_explains_why():
    t, c = make(lambda line, p: BAD)
    w = nexus.run(t, "task", "auto", say=quiet)
    assert len(c.seen) == 1 and "no checks were given" in w["decisions"][0]["why"]


def test_auto_does_not_escalate_an_inconclusive_check():
    t, c = make(lambda line, p: "no confidence line here")
    w = go(t, "auto", check_names=["confidence"], required=["confidence"])
    assert len(c.seen) == 1 and "could not decide" in w["decisions"][-1]["why"]


# ---------------------------------------------------------------- M03 parallel parts

def test_every_part_gets_the_shared_requirements_and_checks():
    t, c = make(lambda line, p: GOOD)
    go(t, "parallel", parts=["add", "subtract"], requirements="Use type hints.")
    assert all("Use type hints." in p and "has_code" in p for _, p in c.seen)


def test_supplied_parts_are_validated():
    t, _ = make(lambda line, p: GOOD)
    with pytest.raises(ValueError):
        go(t, "parallel", parts=[f"part {i}" for i in range(6)])
    with pytest.raises(ValueError):
        go(t, "parallel", parts=["ok", "   "])
    with pytest.raises(ValueError):
        go(t, "parallel", parts=["x" * 5000])


# ---------------------------------------------------------------- M04 failed models count

def test_a_failed_model_counts_towards_the_model_limit():
    t, c = make(lambda line, p: Refused("overloaded"))
    w = go(t, "recovery", limits={"max_models": 1})
    assert len(c.seen) == 1 and w["models_attempted"] == ["sonnet"]
    assert w["status"] in ("failed", "paused")


# ---------------------------------------------------------------- M05 time limits reach the call

def test_the_remaining_time_is_passed_to_the_call(monkeypatch):
    t, c = make(lambda line, p: GOOD)
    seen = {}
    real = t._call

    def spy(*a, **kw):
        seen["timeout"] = kw.get("timeout")
        return real(*a, **kw)
    monkeypatch.setattr(t, "_call", spy)
    go(t, "solo", limits={"max_seconds": 120})
    assert 0 < seen["timeout"] <= 120


# ---------------------------------------------------------------- M06 independent review needs another model

def test_review_with_one_allowed_model_does_not_claim_an_independent_check():
    t, c = make(lambda line, p: GOOD)
    w = go(t, "review", limits={"models": ["sonnet"]})
    assert {ln for ln, _ in c.seen} == {"sonnet"} and len(c.seen) == 1
    assert any(d["choice"] == "no independent review" for d in w["decisions"])


def test_debate_never_reviews_with_the_same_model():
    t, c = make(lambda line, p: GOOD)
    w = go(t, "debate", limits={"models": ["haiku"]})
    assert len(c.seen) == 1 and any(d["choice"] == "no independent review" for d in w["decisions"])


# ---------------------------------------------------------------- M07 model JSON is read strictly

@pytest.mark.parametrize("reply, error", [
    ('["PASS"]', "no JSON object"), ("", "empty"), ("{not json}", "could not be read"),
    ('{"verdict": "MAYBE"}', "verdict"), ('{"verdict": "FAIL", "problems": "x"}', "problems"),
    ('{"verdict": 1}', "verdict"), ("{" + '"a": "' + "x" * 30000 + '"}', "longer"),
])
def test_bad_review_json_is_refused_without_a_crash(reply, error):
    got = nexus.parse_review(reply)
    assert got["verdict"] == "INVALID" and error in got["error"]


def test_an_invalid_review_stops_the_loop_without_a_repair_call():
    t, c = make(lambda line, p: '["PASS"]' if "meet the goal" in p else GOOD)
    w = go(t, "review")
    assert len(c.seen) == 2 and w["decisions"][-1]["choice"] == "review invalid" and w["status"] == "done"


def test_an_invalid_split_falls_back_to_one_part():
    t, c = make(lambda line, p: '{"parts": [1, 2]}' if "independent parts" in p else GOOD)
    w = go(t, "parallel")
    assert w["parts"] == [w["goal"]] and any(d["choice"] == "split invalid" for d in w["decisions"])


# ---------------------------------------------------------------- M08/M09 careful benchmark verdicts

def row(sv, nv, sc=0.01, nc=0.03, scalls=1, ncalls=3, complete=True):
    return {"solo": {"verdict": sv, "cost_usd": sc if complete else None, "cost_complete": complete,
                     "calls": scalls, "seconds": 1},
            "nexus": {"verdict": nv, "cost_usd": nc, "cost_complete": True, "calls": ncalls, "seconds": 1}}


def test_five_failures_on_both_sides_are_not_called_enough():
    out = nexus.compare([row("failed", "failed") for _ in range(5)], "review")
    assert out["verdict"] == "both strategies failed"


def test_equal_calls_are_not_described_as_fewer():
    out = nexus.compare([row("verified", "verified", scalls=2, ncalls=2) for _ in range(5)], "review")
    assert out["verdict"] == "equivalent verified quality" and "same number of calls" in out["why"]


def test_unknown_costs_stay_unknown():
    out = nexus.compare([row("verified", "verified", complete=False) for _ in range(5)], "review")
    assert out["verdict"] == "incomplete accounting information" and out["solo"]["cost_usd"] is None


def test_better_and_cheaper_outcomes_are_named():
    assert nexus.compare([row("failed", "verified", nc=0.005) for _ in range(5)], "r")["verdict"] == \
        "better quality at lower cost"
    assert nexus.compare([row("verified", "verified", nc=0.005) for _ in range(5)], "r")["verdict"] == \
        "lower cost at equivalent quality"
    assert "no statistical confidence" in nexus.compare([row("verified", "verified")] * 5, "r")["note"]


def test_a_stale_copy_loaded_before_the_lock_does_not_run_a_finished_task_again():
    t, c = make(lambda line, p: GOOD)
    run = nexus.Run(t, "task", "solo", say=quiet)
    run.save()
    stale = json.loads(json.dumps(run.w))           # loaded by a second process before the first one finished
    nexus.resume(t, run.w["run_id"], say=quiet)     # the first process finishes the task
    w = nexus.Run(t, "task", workspace=stale, say=quiet).start()
    assert w["status"] == "done" and len(c.seen) == 1


# ---------------------------------------------------------------- third review: historical spend is added, not compared

def legacy_run(t, run_id, spent, max_usd=1.0):
    run = nexus.Run(t, "task", "solo", limits={"max_usd": max_usd}, run_id=run_id, say=quiet)
    legacy = {k: v for k, v in run.w.items() if k not in ("op_ids", "models_attempted", "op_spend", "unrecovered_usd")}
    legacy.update({"spent_usd": spent, "status": "paused"})
    paths.atomic_write_text(run.dir / "workspace.json", json.dumps(legacy))
    return run


def test_new_spending_is_added_to_an_unrecovered_baseline():
    t, c = make(lambda line, p: GOOD)
    legacy_run(t, "nx-aaaaaa0001", 0.30)              # $0.30 spent on 0.24.0, nothing left in the ledger
    w = nexus.resume(t, "nx-aaaaaa0001", say=quiet)
    assert w["status"] == "done" and len(c.seen) == 1
    new = nexus.ledger_spend(w["op_ids"])
    assert new > 0 and w["spent_usd"] == pytest.approx(0.30 + new)   # added, not max(0.30, new)


def test_partly_recovered_history_is_not_counted_twice():
    t, c = make(lambda line, p: GOOD)
    op = t._start_op("nexus", cap_usd=1.0, run_id="nx-aaaaaa0002", mode="solo")
    ledger.write({"kind": "reserve", "res_id": "res_p", "op_id": op.op_id, "amount_usd": 0.20, "basis": "t"})
    ledger.write({"kind": "settle", "res_id": "res_p", "status": "unknown"})
    legacy_run(t, "nx-aaaaaa0002", 0.50)              # recorded $0.50; the ledger still shows $0.20 of it
    w = nexus.load("nx-aaaaaa0002")
    r = nexus.Run(t, w["goal"], workspace=w, say=quiet)
    assert r.w["unrecovered_usd"] == pytest.approx(0.30) and r.spent() == pytest.approx(0.50)
    w = nexus.resume(t, "nx-aaaaaa0002", say=quiet)
    assert w["spent_usd"] == pytest.approx(0.50 + nexus.ledger_spend(w["op_ids"][1:]))


def test_a_trimmed_or_replaced_ledger_never_lowers_the_count_across_resumes():
    t, c = make(lambda line, p: GOOD)
    run = nexus.Run(t, "task", "solo", limits={"max_usd": 1.0}, say=quiet)
    run.save()
    w = nexus.resume(t, run.w["run_id"], say=quiet)
    first = w["spent_usd"]
    assert first > 0
    ledger.ledger_file().write_text("")               # the old entries are gone (expired, rotated or replaced)
    for _ in range(3):
        w2 = nexus.Run(t, w["goal"], workspace=nexus.load(run.w["run_id"]), say=quiet)
        assert w2.spent() == pytest.approx(first)


def test_old_entries_outside_the_32_day_window_still_count(monkeypatch):
    from datetime import timedelta
    t, c = make(lambda line, p: GOOD)
    op = t._start_op("nexus", cap_usd=1.0, run_id="nx-aaaaaa0003", mode="solo")
    real_now = ledger._now
    monkeypatch.setattr(ledger, "_now", lambda: real_now() - timedelta(days=60))
    ledger.write({"kind": "reserve", "res_id": "res_o", "op_id": op.op_id, "amount_usd": 0.4, "basis": "t"})
    ledger.write({"kind": "settle", "res_id": "res_o", "status": "unknown"})
    monkeypatch.setattr(ledger, "_now", real_now)
    assert nexus.ledger_spend([op.op_id]) == pytest.approx(0.4)


def test_nexus_reports_the_real_cost_not_the_reservations():
    t, c = make(lambda line, p: GOOD)
    w = go(t, "solo")
    real = sum(x["cost_usd"] for x in w["tasks"] if x.get("cost_usd") is not None)
    assert w["spent_usd"] == pytest.approx(real)


def test_progress_lines_name_the_model_once():
    t, c = make(lambda line, p: GOOD)
    said = []
    nexus.run(t, "task", "solo", check_names=["has_code"], say=said.append)
    assert any(s.strip() == "✔ build by sonnet" for s in said)
