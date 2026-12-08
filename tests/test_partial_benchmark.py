"""Fix 3: fair recommendations after a partial benchmark run."""

import pytest

from thrift_router.benchmark import (example_path, load_spec, recommend, run_benchmark, save_rule,
                                     shared_comparison, summarise)

SPEC = {"max_tokens": 400}


def row(input_id, status, cost):
    return {"input": input_id, "status": status, "cost_usd": cost, "cost_complete": True, "latency_ms": 10,
            "problems": "" if status == "verified" else "expected: wrong total", "model_ids": ["m"]}


def test_old_logic_would_have_rewarded_the_easier_sample():
    """Reproduces the reviewed failure: per-strategy rates on different inputs."""
    easy_only = [row("easy", "verified", 0.001)]
    with_hard = [row("easy", "verified", 0.002), row("hard", "failed", 0.002)]
    old = recommend({"A": summarise(easy_only, SPEC), "B": summarise(with_hard, SPEC)}, ["A", "B"])
    assert old["strategy"] == "A"  # 100% vs 50%: A "won" only because it never faced the hard case


def test_zero_shared_cases_is_insufficient_evidence():
    results = {"A": [row("x", "verified", 0.001)], "B": [row("y", "verified", 0.001)]}
    comparison, evidence, rec = shared_comparison(results, ["A", "B"], ["x", "y"], SPEC, stopped="budget")
    assert evidence["shared"] == 0 and evidence["excluded"] == 2
    assert rec["strategy"] is None and rec["status"] == "insufficient_evidence"
    assert comparison["A"]["attempted"] == 0 and comparison["A"]["cost_per_accepted_usd"] is None


def test_too_few_shared_cases_is_insufficient_evidence_and_blocks_saving():
    results = {"A": [row("easy", "verified", 0.001)],
               "B": [row("easy", "verified", 0.002), row("hard", "failed", 0.002)]}
    _, evidence, rec = shared_comparison(results, ["A", "B"], ["easy", "hard"], SPEC, stopped="budget")
    assert evidence["shared"] == 1 and rec["status"] == "insufficient_evidence" and rec["strategy"] is None
    hard = next(x for x in evidence["excluded_inputs"] if x["input"] == "hard")
    assert "not completed by A" in hard["reason"]
    report = {"recommendation": rec, "strategies": {}, "comparison": {}, "name": "t", "time": "now", "demo": True,
              "pricing_version": "x"}
    with pytest.raises(ValueError, match="insufficient evidence"):
        save_rule("w", report, SPEC, strategy="A")


def test_partial_run_with_enough_shared_cases_compares_the_same_inputs():
    planned = ["e1", "e2", "e3", "e4", "hard"]
    results = {
        # A only finished the three easy inputs (all passed): 100% on its own sample
        "A": [row("e1", "verified", 0.004), row("e2", "verified", 0.004), row("e3", "verified", 0.004)],
        # B also faced the hard one and failed it: 75% on its own sample, but cheaper per input
        "B": [row("e1", "verified", 0.002), row("e2", "verified", 0.002), row("e3", "verified", 0.002),
              row("hard", "failed", 0.002)],
    }
    comparison, evidence, rec = shared_comparison(results, ["A", "B"], planned, SPEC, stopped="budget")
    assert evidence == {**evidence, "planned": 5, "shared": 3, "excluded": 2}
    assert comparison["A"]["accepted"] == comparison["B"]["accepted"] == 3
    assert rec["strategy"] == "B", "on the same inputs B is equally reliable and cheaper"
    # full-run spending stays visible, including the excluded hard input
    assert abs(summarise(results["B"], SPEC)["total_cost_usd"] - 0.008) < 1e-9
    assert abs(comparison["B"]["total_cost_usd"] - 0.006) < 1e-9


def test_failed_shared_case_stays_in_the_comparison():
    results = {"A": [row(i, "verified", 0.001) for i in ("a", "b", "c")],
               "B": [row("a", "verified", 0.0005), row("b", "failed", 0.0005), row("c", "verified", 0.0005)]}
    comparison, _, rec = shared_comparison(results, ["A", "B"], ["a", "b", "c"], SPEC)
    assert comparison["B"]["failed"] == 1 and comparison["B"]["accepted"] == 2
    assert abs(comparison["B"]["cost_per_accepted_usd"] - 0.0015 / 2) < 1e-9, "failed attempts are paid for"
    assert rec["strategy"] == "A", "B accepted fewer of the same inputs"


def test_complete_run_still_has_a_valid_winner(tmp_path):
    report, _ = run_benchmark(load_spec(example_path("invoices-hard")), demo=True, max_usd=5, out=tmp_path,
                              on_event=lambda m: None)
    assert report["evidence"]["shared"] == report["evidence"]["planned"] == 5
    assert report["recommendation"]["strategy"] == "baseline" and report["recommendation"]["status"] == "ok"


def test_a_real_partial_run_reports_its_evidence(tmp_path):
    spec = load_spec(example_path("invoices"))
    report, folder = run_benchmark(spec, demo=True, max_usd=0.012, out=tmp_path, on_event=lambda m: None)
    ev = report["evidence"]
    assert report["stopped"] and ev["planned"] == 8 and ev["shared"] + ev["excluded"] == 8
    assert all(x["reason"].startswith("not completed by") for x in ev["excluded_inputs"])
    for s, v in report["comparison"].items():
        assert v["attempted"] == ev["shared"]
    md = (folder / "benchmark.md").read_text(encoding="utf-8")
    assert "completed by every strategy" in md and "Everything that ran" in md
