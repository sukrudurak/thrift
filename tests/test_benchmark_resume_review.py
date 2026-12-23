"""Review fixes for safe resume and judging (PR #1). Demo client and fakes only: no paid calls."""

import json
import time

import pytest

from thrift_router import Thrift, allowance, ledger
from thrift_router import benchmark as bm
from thrift_router.accounting import BudgetExceeded
from thrift_router.benchmark import Progress, example_path, load_spec, run_benchmark
from thrift_router.demo_client import DemoClient

KEEP = {"allowance": {"keep_five_hour_percent": 25, "keep_weekly_percent": 10, "stale_after_minutes": 15}}
quiet = dict(on_event=lambda m: None)


def spec(n=1, strategies=("haiku", "sonnet"), judge=False):
    s = load_spec(example_path("invoices"))
    s["inputs"] = s["inputs"][:n]
    s["strategies"] = list(strategies)
    s["judge"] = {"enabled": judge, "model": "haiku"}
    return s


def events(folder):
    return [json.loads(x) for x in (folder / "progress.jsonl").read_text().splitlines() if x.strip()]


def inconclusive(*_a, **_k):
    return {"status": "inconclusive", "answer": "an answer", "cost_usd": 0.01, "cost_complete": True,
            "latency_ms": 1, "problems": "", "model_ids": ["m"], "path": "1 direct call"}


def test_a_half_written_line_does_not_swallow_the_next_event(tmp_path):
    p = Progress(tmp_path, {"a": 1}, ["x"])
    with (tmp_path / "progress.jsonl").open("a") as f:
        f.write('{"event": "done", "inp')                # crash in the middle of a line
    p.sent("i1", "x")
    again = Progress(tmp_path, {"a": 1}, ["x"], resume=True)
    assert ("i1", "x") in again.unknown                  # the sent marker survived


def test_judge_spending_is_restored_on_resume(tmp_path):
    out = tmp_path / "run"
    t = Thrift(client=DemoClient(), demo=True)
    first, _ = run_benchmark(spec(), thrift=t, out=out, **quiet)
    with (out / "progress.jsonl").open("a") as f:
        f.write(json.dumps({"event": "judge_spend", "input": "x", "strategy": "haiku", "cost_usd": 0.05}) + "\n")
    again, _ = run_benchmark(spec(), thrift=t, out=out, resume=True, **quiet)
    assert again["judge_cost_usd"] == pytest.approx(0.05)
    assert again["earlier_spend_usd"] == pytest.approx(first["strategies"]["haiku"]["total_cost_usd"]
                                                      + first["strategies"]["sonnet"]["total_cost_usd"] + 0.05)


def test_money_held_by_unknown_outcomes_counts_on_resume(tmp_path):
    out = tmp_path / "run"
    t = Thrift(client=DemoClient(), demo=True)
    run_benchmark(spec(), thrift=t, out=out, **quiet)
    kept = [e for e in events(out) if not (e.get("event") in ("answered", "done") and e["strategy"] == "sonnet")]
    (out / "progress.jsonl").write_text("".join(json.dumps(e) + "\n" for e in kept))
    run_id = next(e["run_id"] for e in events(out) if e.get("event") == "start")
    ledger.write({"kind": "reserve", "res_id": "lost-1", "op_id": "old", "amount_usd": 0.3,
                  "run_id": run_id})                                                    # this run's, never settled
    ledger.write({"kind": "reserve", "res_id": "other", "op_id": "x", "amount_usd": 9.0})  # someone else's
    said = []
    report, _ = run_benchmark(spec(), thrift=t, out=out, resume=True, on_event=said.append)
    assert report["held_usd"] == pytest.approx(0.3)
    assert any("still held" in m for m in said)


def test_paid_calls_before_a_refusal_keep_the_attempt_unknown(tmp_path, monkeypatch):
    out = tmp_path / "run"
    t = Thrift(client=DemoClient(), demo=True)

    def paid_then_refused(self, *a, **k):
        ledger.write({"kind": "reserve", "res_id": "r", "op_id": "o", "amount_usd": 0.02})
        ledger.write({"kind": "call", "op_id": "o", "cost_usd": 0.02, "role": "receptionist"})
        raise BudgetExceeded("over the limit")

    monkeypatch.setattr(bm.Runner, "direct", paid_then_refused)
    report, _ = run_benchmark(spec(strategies=("haiku",)), thrift=t, out=out, **quiet)
    kinds = [e["event"] for e in events(out)]
    assert "not_sent" not in kinds and "partial_spend" in kinds
    assert report["unknown_outcomes"] and report["earlier_spend_usd"] == 0
    report, _ = run_benchmark(spec(strategies=("haiku",)), thrift=t, out=out, resume=True, **quiet)
    assert report["earlier_spend_usd"] == pytest.approx(0.02)       # its cost is kept
    assert report["unknown_outcomes"]                               # not repeated without permission


def test_a_refusal_before_anything_is_sent_is_not_sent(tmp_path, monkeypatch):
    out = tmp_path / "run"
    monkeypatch.setattr(bm.Runner, "direct", lambda self, *a, **k: (_ for _ in ()).throw(BudgetExceeded("no")))
    run_benchmark(spec(strategies=("haiku",)), thrift=Thrift(client=DemoClient(), demo=True), out=out, **quiet)
    assert "not_sent" in [e["event"] for e in events(out)]


def test_the_answer_is_saved_before_the_judge_and_only_the_judge_is_redone(tmp_path, monkeypatch):
    out = tmp_path / "run"
    t = Thrift(client=DemoClient(), demo=True)
    monkeypatch.setattr(bm.Runner, "direct", lambda self, *a, **k: inconclusive())

    def judge_times_out(self, *a, **k):
        raise TimeoutError("judge timed out")
    monkeypatch.setattr(bm.Runner, "judge", judge_times_out)
    with pytest.raises(TimeoutError):
        run_benchmark(spec(strategies=("haiku",), judge=True), thrift=t, out=out, **quiet)
    assert "answered" in [e["event"] for e in events(out)]

    def must_not_run(self, *a, **k):
        raise AssertionError("the answer was asked for again")
    monkeypatch.setattr(bm.Runner, "direct", must_not_run)
    judged = []
    monkeypatch.setattr(bm.Runner, "judge", lambda self, *a, **k: judged.append(1) or ("PASS", "fine"))
    report, _ = run_benchmark(spec(strategies=("haiku",), judge=True), thrift=t, out=out, resume=True, **quiet)
    assert judged == [] and report["unknown_outcomes"] == [f"{spec()['inputs'][0]['id']} (haiku, judge)"]
    assert t.before_paid_call is None and t.call_context == {}       # restored even after the crash
    report, _ = run_benchmark(spec(strategies=("haiku",), judge=True), thrift=t, out=out, resume=True,
                              retry_unknown=True, **quiet)
    assert judged == [1] and report["rows"]["haiku"][0]["status"] == "accepted_by_judge"
    assert not report["unknown_outcomes"]


def test_local_results_are_never_sent_to_the_paid_judge(tmp_path, monkeypatch):
    s = load_spec(example_path("classroar-bingo"))
    s["inputs"] = s["inputs"][:1]
    s["strategies"] = ["local"]
    s["judge"] = {"enabled": True, "model": "haiku"}
    monkeypatch.setattr(bm.Runner, "local", lambda self, item: {**inconclusive(), "cost_usd": 0.0, "model_calls": 0})
    judged = []
    monkeypatch.setattr(bm.Runner, "judge", lambda self, *a, **k: judged.append(1) or ("PASS", ""))
    run_benchmark(s, thrift=Thrift(client=DemoClient(), demo=True), out=tmp_path / "run", **quiet)
    assert judged == []


def test_allowance_is_checked_before_every_call_not_once_per_attempt(tmp_path):
    class PausesAfterFirst(DemoClient):
        def __init__(self):
            super().__init__()
            self.creates = 0
            create = self.messages.create

            def counted(**kwargs):
                self.creates += 1
                allowance.simulate(five_hour_used=90, weekly_used=10)  # another terminal used it up
                return create(**kwargs)
            self.messages.create = counted

    client = PausesAfterFirst()
    t = Thrift(client=client, demo=True, config=KEEP)
    allowance.simulate(five_hour_used=10, weekly_used=10, now=time.time())
    report, out = run_benchmark(spec(strategies=("thrift",)), thrift=t, out=tmp_path / "run", max_usd=5, **quiet)
    assert client.creates == 1 and report["paused"]                 # the second call of the route never went
    assert report["unknown_outcomes"]                               # one call was made: kept, not repeated
    assert t.before_paid_call is None                               # the gate is removed after the run


def test_benchmark_calls_are_labelled_for_usage_xray(tmp_path):
    t = Thrift(client=DemoClient(), demo=True)
    run_benchmark(spec(strategies=("thrift",)), thrift=t, out=tmp_path / "run", **quiet)
    calls = [e for e in ledger.read_all() if e.get("kind") == "call"]
    assert calls and all(c.get("context") == "benchmark" for c in calls)
    assert t.call_context == {}


def test_shared_files_are_written_atomically_and_a_bad_cache_is_ignored(tmp_path):
    import threading
    from thrift_router import discovery, paths
    target = tmp_path / "readings.json"
    errors = []

    def writer(n):
        for i in range(50):
            paths.atomic_write_text(target, json.dumps({"writer": n, "i": i, "pad": "x" * 2000}))

    def reader():
        for _ in range(200):
            try:
                if target.exists():
                    json.loads(paths.read_text_shared(target))
            except ValueError as e:
                errors.append(e)

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(3)] + [threading.Thread(target=reader)]
    [th.start() for th in threads]
    [th.join() for th in threads]
    assert errors == [] and not list(tmp_path.glob("*.tmp"))

    (paths.data_dir() / "models_cache.json").write_text("")           # half-written by another process
    assert discovery.get_catalogue(DemoClient())                        # asks again instead of crashing



def test_a_paused_judge_is_done_on_the_next_resume(tmp_path, monkeypatch):
    out = tmp_path / "run"
    t = Thrift(client=DemoClient(), demo=True)
    monkeypatch.setattr(bm.Runner, "direct", lambda self, *a, **k: inconclusive())
    pause = bm.AllowancePause(allowance.check(KEEP))
    monkeypatch.setattr(bm.Runner, "judge", lambda self, *a, **k: (_ for _ in ()).throw(pause))
    report, _ = run_benchmark(spec(strategies=("haiku",), judge=True), thrift=t, out=out, **quiet)
    assert report["paused"] and "done" not in [e["event"] for e in events(out)]
    monkeypatch.setattr(bm.Runner, "judge", lambda self, *a, **k: ("PASS", "ok"))
    report, _ = run_benchmark(spec(strategies=("haiku",), judge=True), thrift=t, out=out, resume=True, **quiet)
    assert report["rows"]["haiku"][0]["status"] == "accepted_by_judge"


def test_a_crash_after_a_paid_call_keeps_its_cost(tmp_path, monkeypatch):
    out = tmp_path / "run"

    def paid_then_lost(self, *a, **k):
        ledger.write({"kind": "reserve", "res_id": "r", "op_id": "o", "amount_usd": 0.02})
        ledger.write({"kind": "call", "op_id": "o", "cost_usd": 0.02, "role": "receptionist"})
        raise TimeoutError("answer lost")

    monkeypatch.setattr(bm.Runner, "direct", paid_then_lost)
    t = Thrift(client=DemoClient(), demo=True)
    with pytest.raises(TimeoutError):
        run_benchmark(spec(strategies=("haiku",)), thrift=t, out=out, **quiet)
    assert any(e["event"] == "partial_spend" and e["cost_usd"] == 0.02 for e in events(out))
    assert t.before_paid_call is None and t.call_context == {}


def test_a_baseline_function_waits_for_the_allowance(tmp_path, monkeypatch):
    s = spec(strategies=("baseline",))
    s["baseline"] = {"function": "nowhere:fn"}
    called = []
    monkeypatch.setattr(bm.Runner, "function", lambda self, item: called.append(1))
    allowance.simulate(five_hour_used=95, weekly_used=10)
    t = Thrift(client=DemoClient(), demo=True, config=KEEP)
    report, _ = run_benchmark(s, thrift=t, out=tmp_path / "run", allow_function_spend=True, **quiet)
    assert called == [] and report["paused"]


def test_the_effort_fallback_request_is_checked_too(monkeypatch):
    t = Thrift(client=DemoClient(), demo=True)
    gate = []
    t.before_paid_call = lambda: gate.append(1)

    class EffortRejected(Exception):
        status_code = 400

    real = t.client.messages.create
    calls = []

    def create(**kw):
        calls.append(1)
        if len(calls) == 1:
            raise EffortRejected("effort is not supported")
        return real(**kw)
    t.client.messages.create = create
    rung = {"model": {**t.ladder[0]["model"], "effort_supported": True, "effort_levels": ["low"]}, "effort": "low"}
    from thrift_router.accounting import Operation
    t._call(Operation("test"), rung, 50, "sys", [{"role": "user", "content": "hi"}], "answer", 0, "other")
    assert len(calls) == 2 and len(gate) == 2
