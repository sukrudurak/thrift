"""Model Day (roadmap item 11): new models, re-run saved workloads within a budget, never change rules."""

import json
import shutil

from thrift_router import Thrift, modelday, paths
from thrift_router.benchmark import example_path
from thrift_router.demo_client import DemoClient


def rule_for(spec_path, model="claude-haiku-4-5"):
    return {"route": [{"model": model, "max_tokens": 300}], "required_checks": ["json"],
            "validated": {"spec_path": str(spec_path), "benchmark": "invoices", "strategy": "haiku"}}


def spec_copy(tmp_path):
    src = example_path("invoices").parent
    shutil.copytree(src, tmp_path / "inv")
    return tmp_path / "inv" / "bench.json"


def test_first_check_records_then_new_models_are_reported():
    t = Thrift(client=DemoClient(), demo=True)
    assert modelday.check(t)["first_check"]
    assert modelday.check(t)["new"] == []
    t.models["haiku"] = {**t.models["haiku"], "id": "claude-haiku-9-9", "created_at": "2027-01-01"}
    new = modelday.check(t)["new"]
    assert [m["id"] for m in new] == ["claude-haiku-9-9"]


def test_upgrades_come_from_pinned_rules_without_saved_state(tmp_path):
    t = Thrift(client=DemoClient(), demo=True)
    rules = {"inv": rule_for(spec_copy(tmp_path))}
    ups = modelday.upgrades(t, rules)
    assert [u["id"] for u in ups] == [t.models["haiku"]["id"]]
    rules["inv"]["route"][0]["model"] = t.models["haiku"]["id"]
    assert modelday.upgrades(t, rules) == []


def test_rules_without_a_benchmark_file_are_skipped():
    jobs, skipped = modelday.plan({"old": {"route": [{"model": "claude-haiku-4-5"}], "validated": {}}},
                                  [{"line": "haiku", "id": "claude-haiku-5-5"}])
    assert jobs == [] and "no benchmark file" in skipped[0][1]


def test_run_compares_and_never_changes_saved_rules(tmp_path):
    t = Thrift(client=DemoClient(), demo=True)
    rules = {"inv": rule_for(spec_copy(tmp_path))}
    before = json.dumps(rules, sort_keys=True)
    r = modelday.run(t, rules, modelday.upgrades(t, rules), budget_usd=1.0, out_dir=tmp_path / "md",
                     on_event=lambda m: None, demo=True)
    assert json.dumps(rules, sort_keys=True) == before
    [x] = r["results"]
    assert x["verdict"] in ("better", "worse", "same", "insufficient evidence")
    assert r["spent_usd"] <= 1.0
    text = modelday.summary(r)
    assert text.startswith("🗓️ Model Day") and "No saved rule was changed" in text and "DEMO" in text


def test_an_empty_budget_runs_nothing(tmp_path):
    t = Thrift(client=DemoClient(), demo=True)
    rules = {"inv": rule_for(spec_copy(tmp_path))}
    r = modelday.run(t, rules, modelday.upgrades(t, rules), budget_usd=0.0, out_dir=tmp_path / "md",
                     on_event=lambda m: None, demo=True)
    assert r["results"][0]["verdict"] == "not run" and r["spent_usd"] == 0


def test_verdicts():
    cur = {"accepted": 8, "attempted": 8, "cost_per_accepted_usd": 0.01}
    assert modelday._verdict(cur, {"accepted": 7, "attempted": 8, "cost_per_accepted_usd": 0.001})[0] == "worse"
    assert modelday._verdict(cur, {"accepted": 8, "attempted": 8, "cost_per_accepted_usd": 0.008})[0] == "better"
    assert modelday._verdict(cur, {"accepted": 8, "attempted": 8, "cost_per_accepted_usd": 0.0101})[0] == "same"


def test_saved_rules_remember_their_benchmark_file(tmp_path):
    from thrift_router.benchmark import load_spec, run_benchmark, save_rule
    path = spec_copy(tmp_path)
    spec = load_spec(str(path))
    report, _ = run_benchmark(spec, demo=True, out=tmp_path / "run", on_event=lambda m: None)
    if report["recommendation"]["strategy"]:
        _, rule = save_rule("inv", report, spec, force=True)
        assert rule["validated"]["spec_path"] == str(path.resolve())


def test_workflow_and_cli(capsys):
    from thrift_router import cli
    cli.main(["model-day", "--workflow"])
    out = capsys.readouterr().out
    assert "thrift-router model-day --run --budget" in out and "THRIFT_HOME" in out


def _family_names_only(t):
    """What the Claude Code backend lists: family names, not model ids (live trial 2)."""
    for line in list(t.models):
        t.models[line] = {**t.models[line], "id": line, "created_at": ""}


def test_family_names_are_never_reported_as_new_models(tmp_path):
    t = Thrift(client=DemoClient(), demo=True)
    _family_names_only(t)
    seen = modelday.check(t)
    assert seen["models"] == {} and seen["new"] == []
    rules = {"inv": rule_for(spec_copy(tmp_path), "claude-haiku-5-5")}
    assert modelday.upgrades(t, rules) == []


def test_subscription_verdict_compares_allowance_not_dollars():
    cur = {"attempted": 6, "accepted": 6, "cost_per_accepted_usd": 0.0, "subscription": True,
           "equiv_per_accepted_usd": 0.001}
    new = {**cur, "equiv_per_accepted_usd": 0.003}
    verdict, why = modelday._verdict(cur, new)
    assert verdict == "worse" and "allowance" in why
    assert modelday._verdict(cur, {**cur})[0] == "same"
    assert modelday._verdict(cur, {**cur, "equiv_per_accepted_usd": 0.0005})[0] == "better"
