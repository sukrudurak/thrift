"""Review 6 (0.27.2): financial integrity across concurrent jobs, providers and restarts.

Deterministic: threads meet at barriers and events, never at sleeps. Every assertion reads the real ledger
files and balances. Simulated providers only: no paid calls, no real allowance.
"""

import json
import threading

import pytest

from thrift_router import Thrift, ledger, nexus, paths
from thrift_router.accounting import Budget, Operation, SettlementConflict
from thrift_router.benchmark import example_path, load_spec, run_benchmark, recommend, summarise
from thrift_router.demo_client import DemoClient

GOAL = "Write a Python function that adds two numbers"


class GatedClient(DemoClient):
    """Each call announces itself, then waits until the test lets it finish."""

    def __init__(self, arrive=None):
        super().__init__()
        self.release, self.arrived = threading.Event(), threading.Event()
        self.arrive = arrive  # an optional barrier shared with other clients
        create = self.messages.create

        def gated(**kw):
            self.arrived.set()
            if self.arrive is not None:
                self.arrive.wait(10)
            assert self.release.wait(20), "never released"
            return create(**kw)
        self.messages.create = gated


class Interrupted(BaseException):
    """Like the process being killed in the middle of a call (not an ordinary error)."""


class InterruptingClient(DemoClient):
    def __init__(self):
        super().__init__()

        def die(**kw):
            raise Interrupted()
        self.messages.create = die


def rows(name):
    file = paths.data_dir() / name
    return [json.loads(x) for x in file.read_text(encoding="utf-8").splitlines() if x.strip()] if file.exists() else []


def ids(entries, key):
    return {e[key] for e in entries if e.get(key)}


def run_thread(fn, out, key):
    def go():
        try:
            out[key] = fn()
        except BaseException as err:  # kept for the assertions
            out[key] = err
    th = threading.Thread(target=go)
    th.start()
    return th


def assert_no_cross_contamination():
    live, demo = rows(ledger.LIVE_LEDGER), rows(ledger.DEMO_LEDGER)
    for key in ("op_id", "res_id", "call_id"):
        assert not ids(live, key) & ids(demo, key), f"{key} appears in both ledgers"
    for res in ids(live, "res_id"):  # every live reservation's settlement is in the live ledger
        assert any(e.get("kind") == "reserve" and e.get("res_id") == res for e in live)
    return live, demo


# ---------------------------------------------------------------- H01: isolation under concurrency

def test_live_nexus_alongside_a_demo_benchmark(tmp_path):
    client = GatedClient()
    live_t, out = Thrift(client=client), {}
    th = run_thread(lambda: nexus.run(live_t, GOAL, "solo", check_names=["has_code"], say=lambda m: None), out, "run")
    assert client.arrived.wait(10)  # the live call is reserved and in flight
    report, _ = run_benchmark(load_spec(example_path("invoices")), demo=True, max_usd=5, out=tmp_path,
                              on_event=lambda m: None)
    assert report["evidence"]["shared"]
    client.release.set()
    th.join(20)
    assert out["run"]["status"] == "done"
    live, demo = assert_no_cross_contamination()
    run_ops = set(out["run"]["op_ids"])
    assert run_ops <= ids(live, "op_id") and not run_ops & ids(demo, "op_id")
    assert demo and ledger.LEDGER_NAME == ledger.LIVE_LEDGER


def test_live_agent_alongside_a_demo_operation(tmp_path):
    from thrift_router import agent
    (tmp_path / "classify.py").write_text(
        'import anthropic\nclient = anthropic.Anthropic()\n\ndef label(text):\n'
        '    """Label a ticket."""\n    m = client.messages.create(model="claude-opus-5-5", max_tokens=10,\n'
        '        messages=[{"role": "user", "content": "Label: " + text}])\n    return m.content[0].text\n',
        encoding="utf-8")
    first = agent.run(Thrift(client=DemoClient()), "cut my costs", project=tmp_path, say=lambda m: None)
    bench = next(tmp_path.glob("thrift-bench-*"))
    spec = json.loads((bench / "bench.json").read_text(encoding="utf-8"))
    spec["instructions"] = "Label the ticket as billing, bug or other."
    (bench / "bench.json").write_text(json.dumps(spec), encoding="utf-8")
    (bench / "inputs.jsonl").write_text("\n".join(json.dumps({"id": f"t{i}", "text": f"ticket {i}"})
                                                  for i in range(4)), encoding="utf-8")
    before_live = len(rows(ledger.LIVE_LEDGER))
    client = GatedClient()
    out = {}
    th = run_thread(lambda: agent.run(Thrift(client=client), "cut my costs", project=tmp_path, say=lambda m: None),
                    out, "agent")
    assert client.arrived.wait(20)  # the agent's live benchmark is mid-call
    demo_t = Thrift(demo=True)
    demo_t.ask("Write a haiku about tea")  # a demo job finishes while the live one waits
    client.release.set()
    th.join(60)
    assert not isinstance(out["agent"], BaseException), out["agent"]
    live, demo = assert_no_cross_contamination()
    assert len(live) > before_live and demo
    assert first is not None


def test_several_live_nexus_runs_at_once_keep_their_own_spend():
    meet = threading.Barrier(3)
    clients = [GatedClient(arrive=meet), GatedClient(arrive=meet)]
    out = {}
    threads = [run_thread(lambda c=c: nexus.run(Thrift(client=c), GOAL, "solo", say=lambda m: None), out, i)
               for i, c in enumerate(clients)]
    meet.wait(10)  # both calls are reserved and in flight at the same moment
    for c in clients:
        c.release.set()
    for th in threads:
        th.join(20)
    a, b = out[0], out[1]
    assert a["status"] == b["status"] == "done" and not set(a["op_ids"]) & set(b["op_ids"])
    live, demo = assert_no_cross_contamination()
    assert not demo
    for w in (a, b):  # each run's spend is exactly its own calls' cost
        own = [e for e in live if e.get("kind") == "call" and e.get("op_id") in w["op_ids"]]
        assert w["spent_usd"] == pytest.approx(sum(e["cost_usd"] for e in own))


def test_several_demo_operations_at_once_stay_in_the_demo_ledger():
    meet = threading.Barrier(2)
    out = {}

    def demo_job(i):
        t = Thrift(demo=True)
        meet.wait(10)
        return t.ask(f"Write a haiku number {i}")
    threads = [run_thread(lambda i=i: demo_job(i), out, i) for i in range(2)]
    for th in threads:
        th.join(20)
    assert not rows(ledger.LIVE_LEDGER)
    assert len({r.op_id for r in out.values()}) == 2 and len(ids(rows(ledger.DEMO_LEDGER), "op_id")) >= 2


def test_reservation_and_settlement_stay_together_when_the_default_changes_mid_call():
    client = GatedClient()
    t, out = Thrift(client=client), {}
    th = run_thread(lambda: t.ask("What is 2 + 2?", try_once=True, model="haiku"), out, "ask")
    assert client.arrived.wait(10)
    res = [e for e in rows(ledger.LIVE_LEDGER) if e.get("kind") == "reserve"][0]["res_id"]
    ledger.LEDGER_NAME = ledger.DEMO_LEDGER  # another job switches the process default ...
    Thrift(demo=True).ask("Write a haiku")   # ... and finishes completely before the live call returns
    client.release.set()
    th.join(20)
    ledger.LEDGER_NAME = ledger.LIVE_LEDGER
    live, demo = assert_no_cross_contamination()
    assert sorted(e["kind"] for e in live if e.get("res_id") == res) == ["call", "reserve", "settle"]
    assert not any(e.get("res_id") == res for e in demo)


def test_an_exception_in_a_demo_job_leaves_the_thread_on_its_own_ledger():
    with pytest.raises(RuntimeError):
        with ledger.using(ledger.DEMO_LEDGER):
            ledger.write({"kind": "note", "who": "demo"})
            raise RuntimeError("demo job crashed")
    ledger.write({"kind": "note", "who": "live"})
    assert [e["who"] for e in rows(ledger.LIVE_LEDGER)] == ["live"]
    assert [e["who"] for e in rows(ledger.DEMO_LEDGER)] == ["demo"]


def test_stopping_a_background_run_mid_call_settles_its_reservation_in_its_own_ledger():
    client = GatedClient()
    t, out = Thrift(client=client), {}
    r = nexus.Run(t, GOAL, "review", limits={"max_rounds": 1}, say=lambda m: None)
    th = run_thread(r.start, out, "run")
    assert client.arrived.wait(10)
    nexus.control(r.w["run_id"], "stop")
    with ledger.using(ledger.DEMO_LEDGER):
        Thrift(demo=True).ask("Write a haiku")
    client.release.set()
    th.join(20)
    assert out["run"]["status"] == "stopped"
    live, demo = assert_no_cross_contamination()
    reserves = [e for e in live if e.get("kind") == "reserve"]
    settled = {e["res_id"] for e in live if e.get("kind") == "settle"}
    assert reserves and all(e["res_id"] in settled for e in reserves)  # nothing left half-done


def test_an_interrupted_call_survives_a_restart_and_is_not_resent():
    t = Thrift(client=InterruptingClient())
    r = nexus.Run(t, GOAL, "solo", say=lambda m: None)
    with pytest.raises(Interrupted):
        r.start()
    held = ledger.held_reservations()
    assert len(held) == 1 and held[0]["status"] == "in flight"
    after = Thrift(client=DemoClient())  # a fresh start of the program
    assert after.budget.ledger.spend_summary()["today"] == pytest.approx(held[0]["amount_usd"])
    w = nexus.resume(after, r.w["run_id"], say=lambda m: None)
    assert w["status"] == "paused" and "retry-unknown" in w["stop_reason"]
    assert not [e for e in rows(ledger.LIVE_LEDGER) if e.get("kind") == "call"]  # nothing was sent again


# ---------------------------------------------------------------- settlement lifecycle

def budget():
    return Budget(paths.load_config(), ledger.Books(ledger.LIVE_LEDGER))


def test_settling_twice_the_same_way_is_a_no_op_and_a_different_answer_is_refused():
    b, op = budget(), Operation("test")
    res = b.reserve(op, 0.5, "test")
    b.settle(res, "settled", 0.2)
    b.settle(res, "settled", 0.2)
    with pytest.raises(SettlementConflict):
        b.settle(res, "released")
    with pytest.raises(SettlementConflict):
        b.settle(res, "unknown")
    assert len([e for e in rows(ledger.LIVE_LEDGER) if e.get("kind") == "settle"]) == 1
    assert ledger.Books(ledger.LIVE_LEDGER).spend_summary()["today"] == 0.2  # a crash before the call row must not free the money


def test_an_unknown_outcome_is_only_settled_by_reconciliation_with_a_source():
    b, op = budget(), Operation("test")
    res = b.reserve(op, 0.5, "test")
    b.settle(res, "unknown")
    assert ledger.spend_summary()["today"] == 0.5
    with pytest.raises(SettlementConflict):
        b.settle(res, "settled", 0.1)  # not without evidence
    with pytest.raises(ValueError):
        b.reconcile(res, 0.1, "")
    with pytest.raises(ValueError):
        b.reconcile(res, float("nan"), "usage page")
    settled = b.reconcile(res, 0.1, "provider usage page")
    assert budget().reconcile(res, 0.1, "provider usage page") == settled
    assert sum(e.get("status") == "reconciled" for e in ledger.read_all()) == 1
    assert ledger.spend_summary()["today"] == pytest.approx(0.1)
    with pytest.raises(SettlementConflict):
        b.reconcile(res, 0.2, "again")


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -1.0, "0.1", True])
def test_a_cost_that_cannot_be_trusted_is_never_recorded_as_a_cost(bad):
    b, op = budget(), Operation("test")
    res = b.reserve(op, 0.5, "test")
    b.settle(res, "settled", bad)
    last = [e for e in rows(ledger.LIVE_LEDGER) if e.get("kind") == "settle"][-1]
    assert last["status"] == "unknown" and ledger.spend_summary()["today"] == 0.5


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -0.01])
def test_an_amount_that_cannot_be_reserved_stops_before_sending(bad):
    from thrift_router.accounting import CannotEnforceBudget
    with pytest.raises(CannotEnforceBudget):
        budget().reserve(Operation("test"), bad, "test")


def test_reconcile_command_lists_and_settles_after_a_restart(capsys):
    from thrift_router import cli
    b, op = budget(), Operation("test")
    res = b.reserve(op, 0.5, "test")
    b.settle(res, "unknown")
    assert cli.reconcile_main([]) == 0 and res in capsys.readouterr().out
    assert cli.reconcile_main([res, "0.25", "--source", "OpenAI usage page"]) == 0
    assert ledger.spend_summary()["today"] == pytest.approx(0.25)
    assert cli.reconcile_main([]) == 0 and "Nothing is waiting" in capsys.readouterr().out


# ---------------------------------------------------------------- M03: unknown usage is never free

def sub_row(tokens, equiv, status="verified"):
    return {"status": status, "cost_usd": 0.0, "tokens": tokens, "backend": "claude-code", "equiv_usd": equiv}


def test_a_benchmark_with_unknown_usage_has_unknown_allowance_use():
    s = summarise([sub_row(100, 0.001), sub_row(None, 0.0)], {})
    assert s["tokens_per_accepted"] is None and s["equiv_per_accepted_usd"] is None


def test_unknown_usage_never_wins_a_ranking():
    base = {"attempted": 3, "accepted": 3, "cost_per_accepted_usd": 0.0, "total_cost_usd": 0.0, "subscription": True}
    summary = {"baseline": {**base, "tokens_per_accepted": 900, "equiv_per_accepted_usd": 0.009},
               "haiku": {**base, "tokens_per_accepted": None, "equiv_per_accepted_usd": None}}
    rec = recommend(summary, list(summary))
    assert rec["strategy"] == "baseline" and "insufficient evidence on allowance" in rec["why"]


def test_model_day_never_calls_unknown_allowance_the_same():
    from thrift_router import modelday
    cur = {"attempted": 3, "accepted": 3, "cost_per_accepted_usd": 0.0, "subscription": True,
           "equiv_per_accepted_usd": 0.002}
    verdict, why = modelday._verdict(cur, {**cur, "equiv_per_accepted_usd": None})
    assert "unknown" in why and "no saving" in why


def test_subscription_token_cap_counts_runs_with_unknown_usage_at_their_hold():
    from conftest import UsageOnlyClient
    t = Thrift(client=UsageOnlyClient(None), demo=True, backend="claude-code")
    t.backend = "claude-code"
    t.config.setdefault("subscription", {})["max_tokens_per_day"] = 10**9
    for _ in range(3):
        t.ask("What is 2 + 2?", try_once=True, model="haiku")
    held = t.subscription_tokens_today()
    assert held > 0  # three unmeasured runs still count against the cap
    t.config["subscription"]["max_tokens_per_day"] = held  # the cap is now full
    from thrift_router.accounting import BudgetExceeded
    with pytest.raises(BudgetExceeded):
        t.ask("What is 2 + 2?", try_once=True, model="haiku")


def test_reports_show_unknown_subscription_usage_in_the_cli_and_dashboard(tmp_path, capsys):
    from thrift_router import cli
    from conftest import UsageOnlyClient
    t = Thrift(client=UsageOnlyClient(None), demo=True, backend="claude-code")
    t.backend = "claude-code"
    result = t.ask("What is 2 + 2?", try_once=True, model="haiku")
    assert result.tokens is None and result.api_equivalent_usd is None
    data = t.report_data(1)
    assert data["subscription"]["unknown_runs"] == 1
    text = t.report(1)
    assert "Runs with unknown usage: 1" in text and "measured runs only" in text


def test_a_nexus_task_with_unknown_usage_keeps_its_answer_and_is_not_resent_on_resume():
    from conftest import UsageOnlyClient
    t = Thrift(client=UsageOnlyClient(None))
    w = nexus.run(t, GOAL, "solo", check_names=["has_code"], say=lambda m: None)
    task = w["tasks"][0]
    assert task["status"] == "done" and task["usage_unknown"] and task["tokens"] is None
    assert task["cost_usd"] is None and "cost unknown" in nexus.summary(w)
    again = Thrift(client=UsageOnlyClient(None))
    nexus.resume(again, w["run_id"], say=lambda m: None)
    calls = [e for e in rows(ledger.LIVE_LEDGER) if e.get("kind") == "call"]
    assert len(calls) == 1  # finished, so nothing was sent again


def test_nexus_does_not_resend_if_call_record_write_fails_after_settlement(monkeypatch):
    from conftest import CountingClient

    client = CountingClient()
    t = Thrift(client=client)
    write = ledger.write

    def interrupted(row):
        if row["kind"] == "call":
            raise OSError("fixture: failed to append call")
        return write(row)

    monkeypatch.setattr(ledger, "write", interrupted)
    w = nexus.run(t, "offline fixture", mode="recovery", say=lambda *_: None)
    assert w["status"] == "paused" and client.creates == 1
    monkeypatch.setattr(ledger, "write", write)
    fresh = Thrift(client=client)
    nexus.resume(fresh, w["run_id"], say=lambda *_: None)
    assert client.creates == 1 and client.options["max_retries"] == 0
    actual = [e["actual_usd"] for e in ledger.read_all() if e["kind"] == "settle"]
    assert len(actual) == 1 and ledger.spend_summary()["today"] == actual[0] > 0


@pytest.mark.parametrize("legacy", [False, True])
def test_interrupted_demo_run_refuses_live_resume(legacy):
    demo = Thrift(demo=True)
    w = nexus.run(demo, GOAL, mode="solo", say=lambda *_: None)
    w["status"] = "paused"
    if legacy:
        w.pop("ledger_name")
    paths.atomic_write_text(nexus.folder() / w["run_id"] / "workspace.json", json.dumps(w))
    before = demo.budget.ledger.read_all()
    live = Thrift(client=DemoClient())
    with pytest.raises(ValueError, match="ledger"):
        nexus.resume(live, w["run_id"], say=lambda *_: None)
    assert demo.budget.ledger.read_all() == before
    assert not live.budget.ledger.read_all()


def test_unresolved_hold_survives_calendar_rollover_and_reconciles_today(monkeypatch, capsys):
    from datetime import timedelta
    from thrift_router.cli import reconcile_main
    from thrift_router import BudgetExceeded

    now = ledger._now()
    monkeypatch.setattr(ledger, "_now", lambda: now - timedelta(days=65))
    b = Budget({"budget": {"daily_usd": 1}}, ledger.Books(ledger.LIVE_LEDGER))
    op = Operation("batch")
    res = b.reserve(op, 0.8, "fixture")
    b.settle(res, "unknown")
    monkeypatch.setattr(ledger, "_now", lambda: now)
    with pytest.raises(BudgetExceeded):
        b.reserve(Operation("ask"), 0.3, "fixture")
    assert ledger.op_committed(op.op_id) == ledger.spend_summary()["month"] == 0.8
    assert reconcile_main([]) == 0 and res in capsys.readouterr().out
    b.reconcile(res, 0.25, "fixture statement")
    assert not ledger.held_reservations()
    assert ledger.spend_summary()["today"] == ledger.spend_summary()["month"] == 0.25
