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


# ---------------------------------------------------------------- review fixes (PR #3)

def test_run_strips_api_billing_and_runs_isolated(monkeypatch):
    seen = {}

    def fake_run(cmd, **kw):
        seen.update(kw, cmd=cmd)
        class Done:
            returncode, stderr = 0, ""
            stdout = json.dumps({"type": "result", "is_error": False, "result": "hi",
                                 "usage": {"input_tokens": 1, "output_tokens": 1}})
        return Done()

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-real")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "x")
    monkeypatch.setattr("thrift_router.claude_code.subprocess.run", fake_run)
    monkeypatch.setattr("thrift_router.claude_code.api_key_setting", lambda: None)
    c = ClaudeCodeClient(cli="claude")
    c._run("haiku", None, "hi", None)
    assert "ANTHROPIC_API_KEY" not in seen["env"] and "ANTHROPIC_AUTH_TOKEN" not in seen["env"]
    assert seen["cwd"] and "--settings" in seen["cmd"] and '{"disableAllHooks": true}' in seen["cmd"]
    assert "--setting-sources" in seen["cmd"]


def test_an_api_key_in_claude_code_settings_is_refused(tmp_path, monkeypatch):
    (tmp_path / "settings.json").write_text(json.dumps({"apiKeyHelper": "echo key"}))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    with pytest.raises(ClaudeCodeError, match="bill"):
        ClaudeCodeClient(cli="claude")


def test_unknown_backend_and_wrong_client_are_refused():
    with pytest.raises(ValueError, match="Unknown backend"):
        Thrift(backend="claude_code", demo=True)

    class ApiLike:
        pass
    with pytest.raises(ValueError, match="Claude Code client"):
        Thrift(backend="claude-code", client=ApiLike())


def test_a_lost_run_without_res_id_does_not_break_the_report():
    def lost(model, system, prompt, effort):
        raise ClaudeCodeError("claude -p failed: connection dropped")  # not recognised: usage unknown
    t = Thrift(client=ClaudeCodeClient(runner=lost))
    with pytest.raises(ClaudeCodeError):
        t.ask("hi", model="haiku", try_once=True)
    call = [e for e in ledger.read_all() if e.get("kind") == "call"][-1]
    assert call["outcome"] == "lost" and call["cost_usd"] is None
    ledger.held_reservations(7)                                     # no KeyError
    text = t.report() if hasattr(t, "report") else ledger.build_report(t.prices, t.config["budget"])
    assert "Runs with unknown usage: 1" in text
    assert t.subscription_tokens_today() > 0                        # the lost run's reservation still counts


def test_error_result_keeps_its_usage():
    def err(model, system, prompt, effort):
        out = json.dumps({"type": "result", "is_error": True, "result": "max turns",
                          "usage": {"input_tokens": 70, "output_tokens": 5, "cache_read_input_tokens": 25}})
        return parse(out, asked_model=model)
    t = Thrift(client=ClaudeCodeClient(runner=err))
    with pytest.raises(ClaudeCodeError):
        t.ask("hi", model="haiku", try_once=True)
    call = [e for e in ledger.read_all() if e.get("kind") == "call"][-1]
    assert call["outcome"] == "error" and call["input_tokens"] == 70 and call["cache_read_input_tokens"] == 25
    assert t.subscription_tokens_today() == 100


def test_failure_before_sending_releases_the_reservation():
    def refused(model, system, prompt, effort):
        return parse("", "error: unknown option '--foo'", 1, model)
    t = Thrift(client=ClaudeCodeClient(runner=refused))
    with pytest.raises(ClaudeCodeError):
        t.ask("hi", model="haiku", try_once=True)
    assert t.subscription_tokens_today() == 0
    assert not [e for e in ledger.read_all() if e.get("kind") == "call"]


def test_token_cap_counts_cache_reads():
    def cached(model, system, prompt, effort):
        out = json.dumps({"type": "result", "is_error": False, "result": "ok\nCONFIDENCE: 9/10",
                          "usage": {"input_tokens": 10, "output_tokens": 10, "cache_read_input_tokens": 500}})
        return parse(out, asked_model=model)
    t = Thrift(client=ClaudeCodeClient(runner=cached))
    t.ask("hi", model="haiku", try_once=True)
    assert t.subscription_tokens_today() == 520


def test_files_are_refused_before_any_run(tmp_path):
    from thrift_router.files import FileError
    f = tmp_path / "a.txt"
    f.write_text("hello")
    t, fake = make()
    with pytest.raises(FileError, match="Claude Code backend"):
        t.ask("read this", files=[str(f)])
    assert fake.runs == []


def test_batch_status_and_collect_need_the_api():
    t, _ = make()
    for fn in (t.batch_status, t.batch_collect):
        with pytest.raises(ValueError, match="Batches need the API"):
            fn("msgbatch_x")


def test_result_and_request_use_the_model_that_answered():
    t, _ = make()
    r = t.ask("hello", model="sonnet", try_once=True)
    assert r.model_id == "claude-sonnet-5-5"
    req = [e for e in ledger.read_all() if e.get("kind") == "request"][-1]
    assert req["final_model_id"] == "claude-sonnet-5-5"


def test_report_has_a_subscription_section():
    t, _ = make()
    t.ask("hello", model="haiku", try_once=True)
    d = ledger.report_data(t.prices, t.config["budget"])
    assert d["subscription"]["runs"] == 1 and d["subscription"]["tokens"] == 160
    text = ledger.build_report(t.prices, t.config["budget"])
    assert "SUBSCRIPTION" in text and "API calls: 0   Subscription runs: 1" in text


def test_subscription_ranking_uses_tokens_not_dollars():
    from thrift_router.benchmark import recommend
    summary = {
        "haiku": {"attempted": 3, "accepted": 3, "cost_per_accepted_usd": 0.0, "total_cost_usd": 0.0,
                  "tokens_per_accepted": 900, "subscription": True},
        "sonnet": {"attempted": 3, "accepted": 3, "cost_per_accepted_usd": 0.0, "total_cost_usd": 0.0,
                   "tokens_per_accepted": 400, "subscription": True},
    }
    rec = recommend(summary, list(summary))
    assert rec["strategy"] == "sonnet" and "tokens" in rec["why"]


def test_benchmark_resume_refuses_a_different_backend(tmp_path):
    from thrift_router.benchmark import Progress
    spec = {"inputs": [{"id": "a"}], "strategies": ["haiku"]}
    p = Progress(tmp_path, spec, ["haiku", "backend=api", "demo=True"])
    assert p.fingerprint != Progress(tmp_path, spec, ["haiku", "backend=claude-code", "demo=True"], fresh=True).fingerprint


def test_earlier_api_spend_at_the_limit_does_not_block_the_subscription():
    ledger.write({"kind": "call", "op_id": "earlier", "cost_usd": 5.0, "role": "answer", "model_id": "x"})
    t, fake = make(config={"budget": {"strict": True, "daily_usd": 5.0, "monthly_usd": 5.0}})
    t.ask("hello", model="haiku", try_once=True)
    t.ask("hello again")                                              # a full routed request too
    assert len(fake.runs) >= 2


def test_cli_refuses_an_unknown_backend_before_anything_is_sent(monkeypatch):
    from thrift_router import cli
    monkeypatch.delenv("THRIFT_BACKEND", raising=False)
    for args in (["--backend", "claude-cdoe", "hi"], ["--backend=paid", "hi"], ["--backend"]):
        with pytest.raises(SystemExit) as stop:
            cli.main(args)
        assert "must be 'api' or 'claude-code'" in str(stop.value)



def test_backend_text_after_double_dash_is_prompt_text(monkeypatch):
    from thrift_router import cli
    seen = {}
    monkeypatch.setenv("THRIFT_BACKEND", "claude-code")
    monkeypatch.setattr(cli, "_dispatch", lambda argv: seen.setdefault("argv", argv))
    cli.main(["--", "explain", "--backend=api", "--backend", "api"])
    assert seen["argv"] == ["--", "explain", "--backend=api", "--backend", "api"]   # left untouched
    import os
    assert os.environ["THRIFT_BACKEND"] == "claude-code"                            # no switch to the paid API


def test_prompts_and_replies_are_utf8_on_every_system(monkeypatch):
    """Found in the first live run on Windows: without encoding="utf-8" the prompt went to `claude -p`
    in the local code page, so "·" and "’" in a ClassRoar template reached the model as mojibake."""
    seen = {}

    def fake_run(cmd, **kw):
        seen.update(kw)
        class Done:
            returncode, stderr = 0, ""
            stdout = json.dumps({"type": "result", "is_error": False, "result": "ClassRoar · it’s fine",
                                 "usage": {"input_tokens": 1, "output_tokens": 1}})
        return Done()
    monkeypatch.setattr("thrift_router.claude_code.subprocess.run", fake_run)
    monkeypatch.setattr("thrift_router.claude_code.api_key_setting", lambda: None)
    c = ClaudeCodeClient(cli="claude")
    r = c._run("haiku", None, "# ClassRoar · Quiz Bingo – it’s here", None)
    assert seen["encoding"] == "utf-8" and seen["input"] == "# ClassRoar · Quiz Bingo – it’s here"
    assert r.content[0].text == "ClassRoar · it’s fine"


def test_subscription_report_ranks_models_by_tokens_not_zero_dollars():
    t, fake = make()
    t.ask("Explain caching in one paragraph", model="haiku", try_once=True)
    text = t.report(1)
    assert "in tokens: nothing was charged" in text and "100.0%" in text


def test_subscription_ranking_prefers_least_allowance_over_fewest_tokens():
    """Live trial 2: Opus used the fewest tokens, but its tokens weigh far more on the allowance."""
    from thrift_router.benchmark import recommend
    base = {"attempted": 6, "accepted": 6, "cost_per_accepted_usd": 0.0, "total_cost_usd": 0.0, "subscription": True}
    summary = {
        "baseline": {**base, "tokens_per_accepted": 649, "equiv_per_accepted_usd": 0.0060},
        "haiku": {**base, "tokens_per_accepted": 700, "equiv_per_accepted_usd": 0.0009},
        "sonnet": {**base, "tokens_per_accepted": 690, "equiv_per_accepted_usd": 0.0030},
    }
    rec = recommend(summary, list(summary))
    assert rec["strategy"] == "haiku" and "allowance" in rec["why"] and "estimate" in rec["why"]


def test_subscription_ranking_keeps_the_baseline_within_five_percent():
    from thrift_router.benchmark import recommend
    base = {"attempted": 3, "accepted": 3, "cost_per_accepted_usd": 0.0, "total_cost_usd": 0.0, "subscription": True}
    summary = {"baseline": {**base, "equiv_per_accepted_usd": 0.00102},
               "haiku": {**base, "equiv_per_accepted_usd": 0.00100}}
    assert recommend(summary, list(summary))["strategy"] == "baseline"


def test_summarise_adds_allowance_use_only_when_every_row_has_it():
    from thrift_router.benchmark import summarise
    rows = [{"status": "verified", "cost_usd": 0.0, "tokens": 10, "backend": "claude-code", "equiv_usd": 0.001},
            {"status": "verified", "cost_usd": 0.0, "tokens": 10, "backend": "claude-code", "equiv_usd": 0.003}]
    assert summarise(rows, {})["equiv_per_accepted_usd"] == 0.002
    rows[1]["equiv_usd"] = None
    assert summarise(rows, {})["equiv_per_accepted_usd"] is None


def test_report_groups_subscription_runs_by_family():
    """Live trial 2: a benchmark baseline named by id got its own row next to the same family."""
    from thrift_router import ledger as lg
    a = {"kind": "call", "backend": "claude-code", "model_id": "claude-opus-5-5", "model_name": "claude-opus-5-5"}
    b = {"kind": "call", "backend": "claude-code", "model_id": "claude-opus-5-5", "line": "opus",
         "model_name": "Opus (newest, via Code)"}
    assert lg._model_key(a) == lg._model_key(b) == "Opus (via Claude Code)"
    assert lg._model_key({"model_name": "Haiku 4.5"}) == "Haiku 4.5"
