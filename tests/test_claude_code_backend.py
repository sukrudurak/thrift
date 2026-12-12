"""The Claude Code (subscription) backend, with a fake `claude -p`. No real runs, no money."""

import json
import time

import pytest

from thrift_router import Thrift, allowance, ledger
from thrift_router.accounting import BudgetExceeded
from thrift_router.benchmark import example_path, load_spec, run_benchmark
from thrift_router.claude_code import ClaudeCodeClient, ClaudeCodeError, parse, prompt_from

FAMILY_IDS = {"haiku": "claude-haiku-5-5", "sonnet": "claude-sonnet-5-5", "opus": "claude-opus-5-5"}


class FakeClaude:
    """Stands in for `claude -p --output-format json`: records each run and answers like Claude Code."""

    def __init__(self, answer="## Answer\nA clear answer.\nCONFIDENCE: 9/10"):
        self.runs, self.answer = [], answer

    def __call__(self, model, system, prompt, effort):
        self.runs.append({"model": model, "system": system, "prompt": prompt, "effort": effort})
        out = json.dumps({"type": "result", "is_error": False, "result": self.answer, "total_cost_usd": 0.0123,
                          "usage": {"input_tokens": 120, "output_tokens": 40, "cache_creation_input_tokens": 0,
                                    "cache_read_input_tokens": 0},
                          "modelUsage": {FAMILY_IDS.get(model, model): {}}})
        return parse(out, asked_model=model)


def make(answer=None, config=None):
    fake = FakeClaude(answer) if answer else FakeClaude()
    return Thrift(client=ClaudeCodeClient(runner=fake), config=config), fake


def test_models_are_families_and_no_ids_are_hard_coded():
    t, _ = make()
    assert t.backend == "claude-code"
    assert {r["model"]["id"] for r in t.ladder} <= {"haiku", "sonnet", "opus"}


def test_try_once_is_one_run_not_charged_with_the_real_model_id_recorded():
    t, fake = make()
    r = t.ask("Explain caching in one paragraph", model="sonnet", try_once=True)
    assert len(fake.runs) == 1 and fake.runs[0]["model"] == "sonnet"
    call = [e for e in ledger.read_all() if e.get("kind") == "call"][-1]
    assert call["backend"] == "claude-code" and call["cost_usd"] == 0.0
    assert call["model_id"] == "claude-sonnet-5-5"                      # the exact model, from the reply
    assert "not charged" in call["cost_source"] and call["api_equivalent_usd"] == 0.0123
    assert r.backend == "claude-code" and r.api_equivalent_usd == 0.0123 and r.tokens["output_tokens"] == 40


def test_strict_money_budget_does_not_block_subscription_calls():
    t, fake = make(config={"budget": {"strict": True, "daily_usd": 0.01, "monthly_usd": 0.01}})
    t.ask("hello", model="haiku", try_once=True)
    assert len(fake.runs) == 1


def test_token_cap_stops_before_running():
    t, fake = make(config={"subscription": {"max_tokens_per_day": 50}})
    with pytest.raises(BudgetExceeded, match="token cap"):
        t.ask("hello", model="haiku", try_once=True)
    assert fake.runs == []


def test_each_run_has_no_tools_mcp_or_saved_session():
    c = ClaudeCodeClient(cli="claude", runner=FakeClaude())
    cmd = c.command("sonnet", "Be brief.", "high")
    for flag in ("-p", "--tools", "--strict-mcp-config", "--disable-slash-commands", "--no-session-persistence"):
        assert flag in cmd
    assert cmd[cmd.index("--tools") + 1] == "" and cmd[cmd.index("--model") + 1] == "sonnet"
    assert cmd[cmd.index("--effort") + 1] == "high"


def test_errors_and_files_are_clear():
    with pytest.raises(ClaudeCodeError) as err:
        parse("", "Error: not logged in", 1)
    assert err.value.status_code == 400 and "not logged in" in str(err.value)
    with pytest.raises(ClaudeCodeError, match="Files and images"):
        prompt_from([{"role": "user", "content": [{"type": "image", "source": {}}]}])


def test_history_becomes_a_short_transcript():
    p = prompt_from([{"role": "user", "content": "Hi"}, {"role": "assistant", "content": "Hello!"},
                     {"role": "user", "content": "And now?"}])
    assert "User: Hi" in p and "Assistant: Hello!" in p and p.endswith("And now?")


def test_batches_need_the_api():
    t, _ = make()
    with pytest.raises(ValueError, match="Batches need the API"):
        t.batch_submit(["x"])


def test_allowance_pause_works_live_on_this_backend(tmp_path):
    t, fake = make(config={"allowance": {"keep_five_hour_percent": 25}})
    allowance.simulate(five_hour_used=90, weekly_used=10)
    spec = load_spec(example_path("classroar-bingo"))
    spec["strategies"] = ["sonnet"]
    report, _ = run_benchmark(spec, thrift=t, out=tmp_path / "b", on_event=lambda m: None)
    assert report["paused"] and fake.runs == []                          # paused before any Claude Code run
