"""Critical checks that disqualify a route (roadmap item 10). No model calls."""

import pytest

from thrift_router import Thrift, checks
from thrift_router import benchmark as bm
from thrift_router.demo_client import DemoClient


def test_a_critical_check_is_always_required():
    specs = checks.normalise_specs(["json"], [], critical=["expected"])
    exp = next(s for s in specs if s["name"] == "expected")
    assert exp["critical"] and exp["required"]
    assert not next(s for s in specs if s["name"] == "json")["critical"]


def test_rows_record_critical_failures():
    t = Thrift(client=DemoClient(), demo=True)
    spec = {"critical_checks": ["expected"], "checks": [], "required_checks": []}
    runner = bm.Runner(t, spec, 1.0)
    item = {"id": "q7", "expected": "answer key 1,3"}
    bad = runner._judge_local("answer key 2,4", item, [{"cost_usd": 0.001}], 5, ["m"])
    good = runner._judge_local("answer key 1,3", item, [{"cost_usd": 0.001}], 5, ["m"])
    assert bad["critical_failures"] == ["expected"] and bad["status"] == "failed"
    assert good["critical_failures"] == []


def row(input_id, status, cost, critical=()):
    return {"input": input_id, "status": status, "cost_usd": cost, "latency_ms": 1, "model_ids": ["m"],
            "problems": "", "critical_failures": list(critical), "cost_complete": True, "answer": "", "path": "1 direct call"}


def test_a_cheaper_strategy_with_one_critical_failure_is_never_recommended():
    results = {
        "haiku": [row("a", "verified", 0.001), row("b", "verified", 0.001), row("c", "verified", 0.001),
                  row("d", "failed", 0.001, ["expected"])],
        "sonnet": [row(i, "verified", 0.01) for i in "abcd"],
    }
    spec = {"min_shared_cases": 3}
    comparison, _, rec = bm.shared_comparison(results, ["haiku", "sonnet"], list("abcd"), spec)
    assert rec["strategy"] == "sonnet"
    assert rec["disqualified"] == ["haiku"] and "haiku failed a critical check (expected) on 1 input" in rec["why"]


def test_a_critical_failure_outside_the_shared_inputs_still_disqualifies():
    results = {
        "haiku": [row("a", "verified", 0.001), row("b", "verified", 0.001), row("c", "verified", 0.001),
                  row("e", "failed", 0.001, ["expected"])],                     # 'e' isn't shared
        "sonnet": [row(i, "verified", 0.01) for i in "abc"],
    }
    _, _, rec = bm.shared_comparison(results, ["haiku", "sonnet"], list("abce"), {"min_shared_cases": 3})
    assert rec["strategy"] == "sonnet"


def test_when_every_strategy_fails_a_critical_check_nothing_is_recommended():
    results = {s: [row(i, "verified", 0.01) for i in "ab"] + [row("c", "failed", 0.01, ["total"])]
               for s in ("haiku", "sonnet")}
    _, _, rec = bm.shared_comparison(results, ["haiku", "sonnet"], list("abc"), {"min_shared_cases": 3})
    assert rec["strategy"] is None and "Not considered" in rec["why"]


def test_a_disqualified_strategy_cannot_be_saved_as_a_rule(monkeypatch):
    report = {"name": "b", "time": "t", "demo": True, "pricing_version": "x",
              "recommendation": {"strategy": "sonnet", "status": "ok"},
              "comparison": {"haiku": {"critical_failures": [("d", ["expected"])], "model_ids": ["m"],
                                       "accepted": 3, "attempted": 4, "cost_per_accepted_usd": 0.001}}}
    with pytest.raises(ValueError, match="critical check"):
        bm.save_rule("w", report, {"max_tokens": 100}, strategy="haiku")


def test_saved_rules_keep_their_critical_checks_at_run_time(monkeypatch):
    t = Thrift(client=DemoClient(), demo=True)
    t.config.setdefault("workloads", {})["invoices"] = {"route": [{"model": t.ladder[0]["model"]["id"], "max_tokens": 200}],
                               "checks": [], "required_checks": [], "critical_checks": ["json"]}
    seen = {}
    real = checks.normalise_specs

    def spy(*a, **k):
        seen["critical"] = k.get("critical")
        return real(*a, **k)
    monkeypatch.setattr(checks, "normalise_specs", spy)
    t.ask("Total of invoice 4?", workload="invoices")
    assert seen["critical"] == ["json"]


def test_the_report_lists_critical_failures():
    results = {
        "haiku": [row(i, "verified", 0.001) for i in "abc"] + [row("d", "failed", 0.001, ["expected"])],
        "sonnet": [row(i, "verified", 0.01) for i in "abcd"],
    }
    spec = {"min_shared_cases": 3, "max_tokens": 100}
    summary = {s: bm.summarise(rows, spec) for s, rows in results.items()}
    comparison, evidence, rec = bm.shared_comparison(results, ["haiku", "sonnet"], list("abcd"), spec)
    report = {"name": "t", "time": "now", "demo": True, "sample_size": 4, "strategies": summary,
              "comparison": comparison, "evidence": evidence, "rows": results, "recommendation": rec,
              "differences": [], "stopped": None, "paused": None, "unknown_outcomes": [], "earlier_spend_usd": 0,
              "pricing_version": "x", "judge_cost_usd": 0, "judge_model": None,
              "settings": {"max_tokens": 100, "required_checks": [], "baseline": {}}}
    md = bm.to_markdown(report, spec)
    assert "Critical checks failed" in md and "- haiku: d (expected)" in md
