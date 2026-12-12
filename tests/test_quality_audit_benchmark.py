"""Acceptance criteria 5-8: honest checks, call-level audit evidence and the benchmark."""

import json

from conftest import entries
from thrift_router import Thrift, checks
from thrift_router.audit.scan import check_sites, scan_calls
from thrift_router.benchmark import example_path, load_spec, recommend, run_benchmark


# ---------------------------------------------------------------- 5. an unavailable check is never a verified pass

def test_skipped_required_check_is_not_verified():
    t = Thrift(demo=True)
    r = t.ask("a function", mode="code", required_checks=["code_runs"])  # running code is off by default
    run = next(c for c in r.checks if c["name"] == "code_runs")
    assert run["status"] == checks.SKIPPED and run["required"]
    assert r.status == "accepted_unverified"
    assert "verified" != r.status


def test_missing_confidence_is_skipped_not_passed():
    result = checks.run_checks("an answer", checks.normalise_specs(["confidence"]), {"confidence": None})
    assert result[0]["status"] == checks.SKIPPED


def test_timeout_is_inconclusive_and_exit_zero_is_only_ran():
    loop = "```python\nwhile True:\n    pass\n```"
    r = checks.run_checks(loop, checks.normalise_specs(["code_runs"], ["code_runs"]),
                          {"run_code": {"enabled": True, "timeout_seconds": 1}})
    assert r[0]["status"] == checks.INCONCLUSIVE and checks.verdict(r) == "accepted_unverified"
    ok = checks.run_checks("```python\nprint(1)\n```", checks.normalise_specs(["code_runs"]),
                           {"run_code": {"enabled": True}})
    assert ok[0]["status"] == checks.PASSED and "not checked" in ok[0]["reason"]


def test_valid_json_with_wrong_total_fails():
    answer = json.dumps({"invoice_number": "INV-1", "date": "2026-11-03", "total": 1000.0, "currency": "GBP"})
    specs = checks.normalise_specs(["json", "expected"], ["json", "expected"])
    r = checks.run_checks(answer, specs, {"expected": {"total": 1200.0}})
    assert {x["name"]: x["status"] for x in r} == {"json": "passed", "expected": "failed"}
    assert checks.verdict(r) == "failed" and "wrong total" in r[1]["reason"]


def test_every_model_failing_returns_an_explicit_outcome():
    t = Thrift(demo=True)
    r = t.ask("Reply with anything", mode="write", expected={"total": 99}, use_learning=False)
    assert r.status == "failed"
    assert any("Every model on the route failed" in e for e in r.events)


# ---------------------------------------------------------------- 6. cached and uncached calls in one file are judged separately

def test_cached_and_uncached_calls_in_the_same_file(tmp_path):
    long_text = "Follow these detailed rules carefully. " * 200
    (tmp_path / "app.py").write_text(f'''
import anthropic
client = anthropic.Anthropic()
RULES = """{long_text}"""

def cached_step(text):
    return client.messages.create(model="claude-sonnet-5-5", max_tokens=500,
        system=[{{"type": "text", "text": RULES, "cache_control": {{"type": "ephemeral"}}}}],
        messages=[{{"role": "user", "content": text}}])

def uncached_step(text):
    return client.messages.create(model="claude-sonnet-5-5", max_tokens=500, system=RULES,
        messages=[{{"role": "user", "content": text}}])
''')
    sites = scan_calls(tmp_path, [tmp_path / "app.py"])
    by_fn = {s["function"]: s for s in sites}
    assert by_fn["cached_step"]["cache"] is True
    assert by_fn["uncached_step"]["cache"] is False
    findings, _ = check_sites(sites)
    caching = [f for f in findings if f["issue"] == "Long fixed prompt without prompt caching"]
    assert len(caching) == 1 and caching[0]["where"].endswith(f":{by_fn['uncached_step']['where'].split(':')[1]}")
    assert caching[0]["confidence"] == "high"


def test_wrapper_is_reported_as_uncertain(tmp_path):
    (tmp_path / "wrap.py").write_text('''
import anthropic
client = anthropic.Anthropic()

def call_model(model, messages):
    return client.messages.create(model=model, max_tokens=300, messages=messages)

def classify(items):
    return [call_model("claude-opus-5-5", [{"role": "user", "content": i}]) for i in items]
''')
    sites = scan_calls(tmp_path, [tmp_path / "wrap.py"])
    s = sites[0]
    assert s["wrapper"] and s["model"] is None and s["wrapper_callers"]


def test_identical_request_in_loop_is_found(tmp_path):
    (tmp_path / "rep.py").write_text('''
import anthropic
client = anthropic.Anthropic()
def daily(rows):
    for row in rows:
        summary = client.messages.create(model="claude-haiku-5-5", max_tokens=200,
            messages=[{"role": "user", "content": "Summarise our refund policy"}])
''')
    findings, _ = check_sites(scan_calls(tmp_path, [tmp_path / "rep.py"]))
    assert any(f["issue"] == "The same request is sent on every loop iteration" for f in findings)


# ---------------------------------------------------------------- 7. the full-route benchmark includes sorting, retries and escalation

def test_full_route_benchmark_includes_sorting_retries_and_escalation(tmp_path):
    spec = load_spec(example_path("invoices-hard"))
    spec["strategies"] = ["thrift", "rule:haiku>sonnet"]
    report, _ = run_benchmark(spec, demo=True, max_usd=5, out=tmp_path, on_event=lambda m: None)
    from thrift_router import ledger as _l
    with _l.using(_l.DEMO_LEDGER):  # a demo benchmark records in the demo ledger only (0.27.2)
        calls = entries("call")
    full_ops = {c["op_id"] for c in calls if c["role"] == "receptionist"}
    assert full_ops, "the full route made real sorting calls"
    rule_rows = {r["input"]: r for r in report["rows"]["rule:haiku>sonnet"]}
    words = rule_rows["INV-2002 (date written in words)"]
    assert "failed" in words["path"] and words["status"] == "verified", "Haiku's date failed the schema, Sonnet fixed it"
    subtotal = rule_rows["INV-2001 (subtotal before total)"]
    assert subtotal["route_status"] == "verified" and subtotal["status"] == "failed", \
        "the route accepted a schema-valid wrong total; grading with expected values catches it"
    rule_rows = list(rule_rows.values())
    # every strategy's reported cost reconciles with the ledger
    total_rule = sum(r["cost_usd"] for r in rule_rows)
    rule_ops = {c["op_id"] for c in calls if c.get("task_type") == "__benchmark__"}
    ledger_rule = sum(c["cost_usd"] for c in calls if c["op_id"] in rule_ops)
    assert abs(total_rule - ledger_rule) < 1e-6
    v = report["strategies"]["thrift"]
    assert v["latency_ms_mean"] is not None and v["model_ids"]


def test_cost_per_accepted_counts_failures_and_is_unavailable_with_no_pass(tmp_path):
    spec = load_spec(example_path("invoices-hard"))
    spec["strategies"] = ["haiku"]
    report, _ = run_benchmark(spec, demo=True, max_usd=5, out=tmp_path, on_event=lambda m: None)
    assert report["strategies"]["haiku"]["accepted"] == 0
    assert report["strategies"]["haiku"]["cost_per_accepted_usd"] is None


# ---------------------------------------------------------------- 8. the benchmark can recommend the existing setup

def test_benchmark_recommends_the_existing_setup_when_it_is_best(tmp_path):
    report, folder = run_benchmark(load_spec(example_path("invoices-hard")), demo=True, max_usd=5, out=tmp_path,
                                   on_event=lambda m: None)
    assert report["recommendation"]["strategy"] == "baseline"
    md = (folder / "benchmark.md").read_text(encoding="utf-8")
    assert "simulated responses" in md and "not live results" in md.lower()


def test_recommend_prefers_reliability_then_cost():
    summary = {"baseline": {"attempted": 10, "accepted": 10, "cost_per_accepted_usd": 0.010},
               "haiku": {"attempted": 10, "accepted": 7, "cost_per_accepted_usd": 0.001},
               "rule:haiku>sonnet": {"attempted": 10, "accepted": 10, "cost_per_accepted_usd": 0.006}}
    assert recommend(summary, list(summary))["strategy"] == "rule:haiku>sonnet"


def test_saved_rule_skips_sorting_and_pins_models(tmp_path):
    from thrift_router.benchmark import save_rule
    spec = load_spec(example_path("invoices"))
    report, _ = run_benchmark(spec, demo=True, max_usd=5, out=tmp_path, on_event=lambda m: None)
    save_rule("invoice", report, spec, "rule:haiku>sonnet")
    t = Thrift(demo=True)
    r = t.ask(spec["inputs"][5]["text"], workload="invoice")
    calls = [c for c in entries("call") if c["op_id"] == r.op_id]
    assert not any(c["role"] == "receptionist" for c in calls)
    assert set(r.models_used) <= {"claude-haiku-5-5", "claude-sonnet-5-5"}
    # at run time only the schema can be checked, so a well-formed wrong total is still accepted
    assert r.status == "verified" and json.loads(r.answer)["total"] == 1000.0
