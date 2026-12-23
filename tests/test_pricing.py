"""Fix 2: strict budgets are honest about model pricing."""

import pytest

from conftest import CountingClient, entries
from thrift_router import CannotEnforceBudget, Thrift, ledger
from thrift_router.benchmark import example_path, load_spec, run_benchmark


class NewModelClient(CountingClient):
    """The provider has released a new Sonnet that has no configured tariff yet."""

    def __init__(self):
        super().__init__()
        old_list = self.models.list

        def models(limit=100):
            new = {"id": "claude-sonnet-6-0", "display_name": "Claude Sonnet 6", "line": "sonnet",
                   "created_at": "2026-12-01T00:00:00Z", "lifecycle": "active",
                   "capabilities": {"effort": {"supported": True, **{l: {"supported": True}
                                                                    for l in ("low", "medium", "high")}}}}
            return [new] + list(old_list(limit))

        self.models.list = models


STRICT = {"budget": {"strict": True, "daily_usd": 5, "monthly_usd": 50}}


def test_new_model_with_only_a_family_estimate_makes_no_paid_call_in_strict_mode(tmp_path):
    client = NewModelClient()
    t = Thrift(client=client, config=STRICT)
    assert t.rung(1)["model"]["id"] != "claude-sonnet-6-0"  # the newest Sonnet with a price is used instead
    t.ask("Write a haiku", mode="write")
    assert client.creates and all(c["model_id"] != "claude-sonnet-6-0" for c in entries("call"))
    client.creates = 0
    spec = load_spec(example_path("invoices"))
    spec["strategies"] = ["claude-sonnet-6-0"]  # asked for by name: it stops, never a silent swap
    report, _ = run_benchmark(spec, thrift=t, max_usd=1, out=tmp_path, on_event=lambda m: None)
    assert report["stopped"] and "claude-sonnet-6-0" in report["stopped"]
    assert client.creates == 0


def test_a_family_without_any_priced_model_stops_before_spending():
    client = NewModelClient()
    only_new = client.models.list
    client.models.list = lambda limit=100: [m for m in only_new(limit)
                                            if m["line"] != "sonnet" or m["id"] == "claude-sonnet-6-0"]
    t = Thrift(client=client, config=STRICT)
    assert t.rung(1)["model"]["id"] == "claude-sonnet-6-0"
    with pytest.raises(CannotEnforceBudget) as err:
        t.ask("Write a haiku", mode="write")
    assert "claude-sonnet-6-0" in str(err.value) and "ceiling" in str(err.value)
    with pytest.raises(CannotEnforceBudget):
        t.batch_submit(["one", "two"], mode="write")
    assert client.creates == 0


def test_non_strict_mode_uses_a_labelled_estimate():
    t = Thrift(client=NewModelClient(), config={"budget": {"strict": False, "daily_usd": 5, "monthly_usd": 50}})
    r = t.ask("Write a haiku", mode="write")
    call = [c for c in entries("call") if c["op_id"] == r.op_id][-1]
    assert call["model_id"] == "claude-sonnet-6-0" and call["cost_kind"] == "estimate"
    assert call["cost_source"].startswith("estimate:") and "family estimate" in call["cost_source"]
    assert "estimate" in r.cost_source


def test_exact_configured_tariff_works_in_strict_mode():
    cfg = {**STRICT, "prices_usd_per_million_tokens": {"models": {"claude-sonnet-6-0": {"input": 3, "output": 15}}}}
    t = Thrift(client=NewModelClient(), config=cfg)
    r = t.ask("Write a haiku", mode="write")
    call = [c for c in entries("call") if c["op_id"] == r.op_id][-1]
    assert call["cost_kind"] == "exact" and "exact tariff for claude-sonnet-6-0" in call["cost_source"]
    expected = call["input_tokens"] * 3 / 1e6 + call["output_tokens"] * 15 / 1e6
    assert abs(r.cost_usd - expected) < 1e-6 and r.cost_complete


def test_ceiling_is_used_to_reserve_but_never_reported_as_spend():
    cfg = {**STRICT, "prices_usd_per_million_tokens": {
        "ceilings": [{"match": "claude-sonnet-*", "input": 30, "output": 150}], "sonnet": None}}
    t = Thrift(client=NewModelClient(), config=cfg)
    r = t.ask("Write a haiku", mode="write")
    call = [c for c in entries("call") if c["op_id"] == r.op_id][-1]
    reserve = [e for e in entries("reserve") if e["res_id"] == call["res_id"]][0]
    assert call["reserve_rate"] == "ceiling" and "ceiling" in reserve["basis"]
    assert call["cost_usd"] is None and "only a ceiling" in call["cost_source"]
    assert r.cost_usd is None and not r.cost_complete
    ceiling_cost = call["input_tokens"] * 30 / 1e6 + call["output_tokens"] * 150 / 1e6
    assert abs(call["cost_ceiling_usd"] - ceiling_cost) < 1e-6
    # the budget counts the ceiling-priced usage (an upper bound), the report counts no confirmed spend
    assert abs(ledger.spend_summary()["today"] - ceiling_cost) < 1e-6
    data = t.report_data()
    assert data["total_cost"] == 0 and data["unknown_cost_calls"] == 1


def test_ceiling_with_family_estimate_reports_the_estimate_but_budgets_the_ceiling():
    cfg = {**STRICT, "prices_usd_per_million_tokens": {"ceilings": [{"match": "claude-sonnet-*", "input": 30, "output": 150}]}}
    t = Thrift(client=NewModelClient(), config=cfg)
    r = t.ask("Write a haiku", mode="write")
    call = [c for c in entries("call") if c["op_id"] == r.op_id][-1]
    assert call["cost_kind"] == "estimate"
    assert ledger.spend_summary()["today"] >= call["cost_ceiling_usd"] > call["cost_usd"]


def test_demo_uses_clearly_labelled_fixture_prices():
    t = Thrift(demo=True)
    assert "demo fixture" in t.prices["_version"]
    r = t.ask("What is DNS?")
    assert r.pricing_version.startswith("demo fixture")
