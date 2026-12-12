"""Subscription findings 13 and 16, Model Day and Thrift Agent spending order (ChatGPT review M08, M15). No paid calls."""

import json
import os
import sys
import threading
import time

from thrift_router import Thrift, agent, benchmark, ledger, modelday
from thrift_router.accounting import BudgetExceeded
from thrift_router.claude_code import ClaudeCodeClient
from thrift_router.demo_client import DemoClient

sys.path.insert(0, os.path.dirname(__file__))
from test_claude_code_backend import FakeClaude  # noqa: E402


class SlowFake(FakeClaude):
    def __call__(self, *a):
        time.sleep(0.3)
        return super().__call__(*a)


def test_concurrent_runs_cannot_together_pass_the_daily_token_cap():
    fake = SlowFake()
    # each run holds its input bound plus max_tokens; the cap leaves room for about two of them
    t = Thrift(client=ClaudeCodeClient(runner=fake), config={"subscription": {"max_tokens_per_day": 9000}})
    outcomes = []

    def one():
        try:
            t.ask("Explain caching in one paragraph", model="haiku", try_once=True)
            outcomes.append("ran")
        except BudgetExceeded:
            outcomes.append("stopped")
    threads = [threading.Thread(target=one) for _ in range(6)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    held = [e for e in ledger.read_all() if e.get("kind") == "token_reserve"]
    assert outcomes.count("ran") == len(fake.runs) == len(held)
    assert sum(e["tokens"] for e in held) <= 9000 and "stopped" in outcomes


def test_tokens_are_compared_only_between_subscription_runs():
    rows = {"api": {"attempted": 5, "accepted": 5, "tokens_per_accepted": 10, "total_cost_usd": None,
                    "cost_per_accepted_usd": None, "subscription": False, "critical_failures": []},
            "sub": {"attempted": 5, "accepted": 5, "tokens_per_accepted": 900, "total_cost_usd": 0.0,
                    "cost_per_accepted_usd": 0.0, "subscription": True, "critical_failures": []}}
    rec = benchmark._recommend(rows, rows)
    assert "tokens per accepted" not in rec["why"]   # an unknown API cost is not ranked as a cheaper token count


def test_a_demo_of_the_subscription_backend_is_labelled_as_one():
    t = Thrift(client=DemoClient(), demo=True, backend="claude-code")
    assert t.backend == "claude-code"


def test_model_day_never_counts_an_unknown_cost_as_zero(monkeypatch):
    seen = []

    def fake_run(spec, **kw):
        seen.append(kw["max_usd"])
        strat = {s: {"total_cost_usd": None, "unknown_cost_items": 1, "cost_per_accepted_usd": None}
                 for s in spec["strategies"]}
        return ({"strategies": strat, "recommendation": {"status": "insufficient_evidence", "why": "x"},
                 "comparison": strat, "demo": True, "stopped": None}, None)
    monkeypatch.setattr(benchmark, "run_benchmark", fake_run)
    monkeypatch.setattr(benchmark, "load_spec", lambda p: {"strategies": []})
    jobs = [{"rule": f"r{i}", "spec": "x", "current": ["haiku"], "new": "sonnet"} for i in range(2)]
    monkeypatch.setattr(modelday, "plan", lambda rules, new: (jobs, []))
    out = modelday.run(Thrift(client=DemoClient(), demo=True), {"r0": {}, "r1": {}}, ["sonnet"], budget_usd=1.0,
                       demo=True, on_event=lambda m: None)
    assert seen[0] == 0.5 and seen[1] == 0.5 and out["spent_usd"] == 1.0
    assert all(r["cost_complete"] is False for r in out["results"])


CODE = '''import anthropic
client = anthropic.Anthropic()

def a(x):
    return client.messages.create(model="claude-opus-5-5", max_tokens=300, messages=[{"role": "user", "content": "Extract the total: " + x}])

def b(x):
    return client.messages.create(model="claude-opus-5-5", max_tokens=300, messages=[{"role": "user", "content": "Classify: " + x}])
'''


def test_the_agent_spends_nothing_before_your_examples_exist(tmp_path, monkeypatch):
    from thrift_router.audit import report as audit_report
    (tmp_path / "app.py").write_text(CODE)
    real = audit_report.run_audit(tmp_path, do_measure=False, on_event=lambda m: None)
    two = [f for f in real["findings"] if f.get("check") == 2]
    assert two
    second = {**two[0], "id": "F-second01", "issue": "Another model choice", "where": "b.py:1"}
    fake = {**real, "findings": real["findings"] + [second]}   # two model-choice findings: a choice to make
    monkeypatch.setattr(audit_report, "run_audit", lambda *a, **k: fake)
    t = Thrift(client=DemoClient())          # not demo: any model call would be paid
    thought = []
    monkeypatch.setattr(agent, "_think", lambda *a, **k: thought.append(1) or None)
    out = agent.run(t, "cut my costs", tmp_path, say=lambda m: None)
    assert out["stopped"] == "needs your examples" and thought == []
    assert not [e for e in ledger.read_all() if e.get("kind") in ("reserve", "call")]


def test_the_paid_chooser_only_sees_findings_whose_examples_are_ready(tmp_path, monkeypatch):
    findings = [{"id": f"F-{i}", "check": 2, "issue": f"issue {i}", "where": f"a.py:{i}", "evidence": "e"}
                for i in range(3)]
    ready = {"F-1", "F-2"}
    offered = []

    def chooser(t, op, prompt, say):
        offered.append(prompt)
        return '{"pick": "F-0", "why": "unready, but it looks good"}'   # tries to pick the unready one
    monkeypatch.setattr(agent, "_think", chooser)
    pick, why = agent.choose(None, None, findings, lambda m: None, ready=lambda f: f["id"] in ready)
    assert "F-0" not in offered[0] and pick["id"] in ready               # never offered, never picked


def test_one_ready_finding_is_chosen_locally(monkeypatch):
    findings = [{"id": f"F-{i}", "check": 2, "issue": "x", "where": "y", "evidence": "e"} for i in range(3)]
    monkeypatch.setattr(agent, "_think", lambda *a: (_ for _ in ()).throw(AssertionError("no paid call")))
    pick, why = agent.choose(None, None, findings, lambda m: None, ready=lambda f: f["id"] == "F-2")
    assert pick["id"] == "F-2" and "no model call" in why
