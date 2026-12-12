"""Did a saved rule deliver its saving? (roadmap item 9). Ledger only, no model calls."""

from thrift_router import rules

RULE = {"route": [], "validated": {"benchmark": "invoices", "strategy": "haiku", "accepted": "8/8 shared inputs",
                                   "cost_per_accepted_usd": 0.002, "baseline_cost_per_accepted_usd": 0.02,
                                   "demo": False, "saved_at": "2026-12-10T00:00:00+00:00"}}


def req(status, cost, time="2026-12-11T10:00:00+00:00", workload="inv"):
    return {"kind": "request", "workload": workload, "status": status, "cost_usd": cost, "time": time}


def test_too_few_requests_is_insufficient_evidence():
    d = rules.delivery("inv", RULE, [req("verified", 0.002)] * 3)
    assert d["verdict"] == "insufficient evidence" and "3 request(s)" in d["why"]
    assert "estimated_saving_usd" not in d


def test_on_track_with_an_estimated_saving_kept_apart_from_spending():
    d = rules.delivery("inv", RULE, [req("verified", 0.002)] * 12)
    assert d["verdict"] == "on track"
    assert d["observed"]["spent_usd"] == 0.024 and d["observed"]["cost_per_passed_usd"] == 0.002
    assert abs(d["estimated_saving_usd"] - 0.216) < 1e-9
    text = rules.to_text(d)
    assert "$0.0240 spent" in text and "a calculation, not a measurement" in text


def test_below_prediction_says_why():
    rows = [req("verified", 0.004)] * 8 + [req("failed", 0.004)] * 4
    d = rules.delivery("inv", RULE, rows)
    assert d["verdict"] == "below prediction"
    assert "67% of the time, against 100%" in d["why"] and "per passed result" in d["why"]


def test_only_this_rule_and_only_since_it_was_saved():
    rows = ([req("verified", 0.002)] * 10 + [req("failed", 1.0, workload="other")] * 5
            + [req("failed", 1.0, time="2026-12-01T00:00:00+00:00")] * 5)
    d = rules.delivery("inv", RULE, rows)
    assert d["observed"]["requests"] == 10 and d["verdict"] == "on track"


def test_unknown_costs_block_a_cost_verdict():
    d = rules.delivery("inv", RULE, [req("verified", 0.002)] * 10 + [req("verified", None)])
    assert d["verdict"] == "insufficient evidence" and "unknown cost" in d["why"]


def test_demo_evidence_is_flagged():
    rule = {"validated": {**RULE["validated"], "demo": True}}
    assert "SIMULATED" in rules.to_text(rules.delivery("inv", rule, []))


def test_saved_rules_get_a_start_time_and_the_baseline_cost(tmp_path):
    from thrift_router.benchmark import example_path, load_spec, run_benchmark, save_rule
    spec = load_spec(example_path("invoices"))
    report, _ = run_benchmark(spec, demo=True, out=tmp_path / "run", on_event=lambda m: None)
    if not report["recommendation"]["strategy"]:
        return
    _, rule = save_rule("inv", report, spec, force=True)
    v = rule["validated"]
    assert v["saved_at"] and "baseline_cost_per_accepted_usd" in v


def test_cli(capsys, tmp_path, monkeypatch):
    from thrift_router import cli
    monkeypatch.setattr(rules, "all_rules", lambda config=None: {"inv": RULE})
    monkeypatch.setattr(rules.ledger, "read_all", lambda *a, **k: [req("verified", 0.002)] * 12)
    cli.main(["rules"])
    assert "inv: on track" in capsys.readouterr().out
