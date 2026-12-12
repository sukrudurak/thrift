"""Thrift Nexus stage A (roadmap item 19): Claude models working together, only when it helps. No paid calls."""

import json

import pytest

from thrift_router import Thrift, nexus
from thrift_router.demo_client import DemoClient

GOOD = "```python\ndef add(a, b):\n    return a + b\n```"
BAD = "You could add them together."


class Script(DemoClient):
    """Answers chosen per model line and prompt, so each test knows exactly what happens."""

    def __init__(self, rule):
        super().__init__()
        self.rule, self.seen = rule, []
        create = self.messages.create

        def scripted(**kw):
            resp = create(**kw)
            line = next(ln for ln in ("haiku", "sonnet", "opus", "fable") if ln in kw["model"])
            prompt = kw["messages"][-1]["content"]
            self.seen.append((line, prompt))
            text = self.rule(line, prompt)
            if isinstance(text, Exception):
                raise text
            resp.content[0].text = text
            return resp
        self.messages.create = scripted


def make(rule, **kw):
    client = Script(rule)
    return Thrift(client=client, **kw), client


def quiet(*_):
    pass


def go(t, mode, **kw):
    kw.setdefault("check_names", ["has_code"])
    kw.setdefault("required", ["has_code"])
    return nexus.run(t, "Write a Python function that adds two numbers", mode, say=quiet, **kw)


def test_auto_stops_at_one_cheap_model_when_your_checks_pass():
    t, c = make(lambda line, p: GOOD)
    w = go(t, "auto")
    assert w["status"] == "done" and w["result"]["verdict"] == "verified"
    assert [x[0] for x in c.seen] == ["haiku"]
    assert "one cheap model (haiku) was enough" in w["decisions"][-1]["why"]


def test_auto_uses_two_models_only_after_one_model_was_not_verified():
    def rule(line, p):
        if "problems found" in p:
            return GOOD
        if "Does the answer meet the goal" in p:
            return json.dumps({"verdict": "FAIL", "problems": ["no code"]})
        return BAD
    t, c = make(rule)
    w = go(t, "auto")
    lines = [x[0] for x in c.seen]
    assert lines[:2] == ["haiku", "sonnet"] and "opus" in lines
    assert w["mode_used"] == "review" and w["result"]["verdict"] == "verified"


def test_relay_passes_a_handover_and_other_models_text_as_data():
    t, c = make(lambda line, p: json.dumps({"verdict": "PASS"}) if "meet the goal" in p else
                ("1. write it" if "numbered plan" in p else GOOD))
    w = go(t, "relay")
    assert [x[0] for x in c.seen] == ["opus", "sonnet", "haiku"]
    build_prompt = c.seen[1][1]
    assert "<<<plan (" + nexus.UNTRUSTED in build_prompt and "1. write it" in build_prompt
    assert w["handovers"][0]["from"] == "opus" and w["model_reviews"][0]["note"] == "a model's opinion, not proof"


def test_review_is_done_by_a_different_model_and_rounds_are_limited():
    t, c = make(lambda line, p: json.dumps({"verdict": "FAIL", "problems": ["x"]}) if "meet the goal" in p else BAD)
    w = go(t, "review", limits={"max_rounds": 2})
    reviews = [ln for ln, p in c.seen if "meet the goal" in p]
    assert reviews == ["opus", "opus"] and all(ln == "sonnet" for ln, p in c.seen if "meet the goal" not in p)
    assert w["result"]["verdict"] == "failed" and w["decisions"][-1]["choice"] == "round limit"


def test_parallel_gives_each_model_only_its_own_part_and_merges_locally():
    t, c = make(lambda line, p: GOOD)
    w = go(t, "parallel", parts=["add", "subtract"])
    assert len(c.seen) == 2 and "Your part only:\nadd" in c.seen[0][1] and "subtract" not in c.seen[0][1].split("Your part only:")[1]
    assert w["result"]["answer"].startswith("## add") and "## subtract" in w["result"]["answer"]


def test_consensus_says_agreement_is_not_proof_and_prefers_a_checked_answer():
    t, c = make(lambda line, p: GOOD if line == "opus" else BAD)
    w = go(t, "consensus")
    assert w["consensus"]["picked"] == "opus" and "opus" not in w["consensus"]["agreeing"]
    assert w["consensus"]["note"] == "agreement between models is not proof"
    assert w["result"]["verdict"] == "verified"


def test_debate_stops_when_the_critic_has_nothing_left():
    t, c = make(lambda line, p: "NONE" if "weaknesses" in p else GOOD)
    w = go(t, "debate", limits={"max_rounds": 3})
    assert len(c.seen) == 2 and w["decisions"][-1]["choice"] == "debate"


class Refused(Exception):
    """Like the SDK's status errors: the provider answered with an error, so nothing was charged."""
    status_code = 529


def test_recovery_moves_a_refused_task_to_the_next_model():
    t, c = make(lambda line, p: Refused("overloaded") if line == "sonnet" else GOOD)
    w = go(t, "recovery")
    task = w["tasks"][0]
    assert task["status"] == "done" and task["model"] != "sonnet" and task["failures"][0]["model"] == "sonnet"
    assert any(d["choice"] == "recovery" for d in w["decisions"])


def one_call_limit(t):
    """A money limit with room for exactly one Sonnet call: the first reservation fits, and its real
    cost plus the next reservation does not."""
    from thrift_router import ledger
    probe = go(t, "relay", limits={"models": ["sonnet", "haiku"], "max_usd": 1.0})
    reserves = [e["amount_usd"] for e in ledger.read_all() if e.get("kind") == "reserve"
                and e.get("op_id") in probe["op_ids"]]
    plan_cost = probe["tasks"][0]["cost_usd"]
    assert plan_cost + reserves[1] > reserves[0]   # the build can't fit once the plan is paid for
    return reserves[0]


def test_the_money_limit_stops_before_spending_and_resume_never_repeats_work():
    t, c = make(lambda line, p: "1. plan" if "numbered plan" in p else GOOD)
    cap = one_call_limit(t)
    c.seen.clear()
    w = go(t, "relay", limits={"max_usd": cap, "models": ["sonnet", "haiku"]})
    assert w["status"] == "paused" and "limited to" in w["stop_reason"]
    assert [x["status"] for x in w["tasks"]] == ["done", "not sent"]
    sent = len(c.seen)
    w["limits"]["max_usd"] = 1.0
    nexus.paths.atomic_write_text(nexus.folder() / w["run_id"] / "workspace.json", json.dumps(w))
    w2 = nexus.resume(t, w["run_id"], say=quiet)
    assert w2["status"] == "done" and "numbered plan" not in " ".join(p for _, p in c.seen[sent:])


def test_pause_and_stop_take_effect_before_the_next_call():
    t, c = make(lambda line, p: GOOD)
    run = nexus.Run(t, "task", "solo", check_names=["has_code"], say=quiet)
    nexus.control(run.w["run_id"], "pause")
    nexus.paths.atomic_write_text(run.dir / "control", "pause")
    real_start = run.start

    def start_without_clearing():  # the pause arrives after the run started
        import thrift_router.nexus as nx
        orig = nx.control
        nx.control = lambda *a: None
        try:
            return real_start()
        finally:
            nx.control = orig
    w = start_without_clearing()
    assert w["status"] == "paused" and c.seen == []


def test_an_answer_that_was_sent_but_not_saved_is_not_sent_again_without_asking():
    t, c = make(lambda line, p: GOOD)
    run = nexus.Run(t, "task", "solo", check_names=["has_code"], say=quiet)
    run.w["tasks"].append({"id": "build", "title": "build", "role": "build", "status": "sent", "model": "sonnet"})
    run.save()
    w = nexus.resume(t, run.w["run_id"], say=quiet)
    assert w["status"] == "paused" and "outcome unknown" in w["stop_reason"] and c.seen == []
    w = nexus.resume(t, run.w["run_id"], retry_unknown=True, say=quiet)
    assert w["status"] == "done" and len(c.seen) == 1


def test_without_checks_nothing_is_called_verified():
    t, c = make(lambda line, p: GOOD)
    w = nexus.run(t, "task", "solo", say=quiet)
    assert w["result"]["verdict"] == "accepted_unverified"
    assert "nothing could be verified" in nexus.summary(w)


def test_only_allowed_models_take_part():
    t, c = make(lambda line, p: "1." if "numbered plan" in p else (json.dumps({"verdict": "PASS"}) if "goal?" in p else GOOD))
    go(t, "relay", limits={"models": ["haiku", "sonnet"]})
    assert {ln for ln, _ in c.seen} <= {"haiku", "sonnet"}


def test_benchmark_needs_enough_cases_before_any_claim():
    out = nexus.compare([{"id": i, "solo": {"verdict": "verified", "cost_usd": 0.01, "calls": 1, "seconds": 1},
                          "nexus": {"verdict": "verified", "cost_usd": 0.03, "calls": 3, "seconds": 2}} for i in range(3)],
                        "review")
    assert out["verdict"] == "insufficient evidence"
    rows = [{"id": i, "solo": {"verdict": "failed" if i < 3 else "verified", "cost_usd": 0.01, "calls": 1, "seconds": 1},
             "nexus": {"verdict": "verified", "cost_usd": 0.03, "calls": 3, "seconds": 2}} for i in range(6)]
    assert nexus.compare(rows, "review")["verdict"] == "better quality at higher cost"


def test_benchmark_runs_both_on_the_same_inputs_in_demo():
    t = Thrift(client=DemoClient(), demo=True)
    spec = {"inputs": [{"id": "a", "text": "Write a Python function that adds two numbers"}], "checks": ["has_code"],
            "required_checks": ["has_code"]}
    out = nexus.benchmark(t, spec, "review", max_usd=1.0, say=quiet)
    assert out["cases"] == 1 and out["verdict"] == "insufficient evidence"


def test_an_unknown_mode_is_refused():
    t, _ = make(lambda line, p: GOOD)
    with pytest.raises(ValueError):
        nexus.run(t, "task", "gemini", say=quiet)
