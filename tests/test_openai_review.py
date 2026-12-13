"""Independent review of the OpenAI and ChatGPT integration (0.28.0b1, PR #39).

Part 1 checks the account combinations that already behave correctly. Part 2 reproduces confirmed issues
from docs/OPENAI_INTEGRATION_REVIEW.md as strict expected failures: each describes the correct behaviour,
fails today, and turns into an error when it is fixed, so the marker must then be removed.

Simulated providers only: urllib and subprocess are replaced, so nothing is sent and nothing is charged.
"""

import io
import json
import subprocess
from types import SimpleNamespace as NS

import pytest

from thrift_router import Thrift, benchmark, ledger, paths
from thrift_router.accounting import CannotEnforceBudget
from thrift_router.demo_client import DemoClient

IDS = ["gpt-small", "gpt-large"]
RATES = {mid: dict(input=i, output=2 * i, cache_read_multiplier=0.5,
                   batch=dict(input=i / 2, output=i, cache_read_multiplier=0.5)) for i, mid in enumerate(IDS, 1)}


def gpt_config():
    return dict(openai_models=list(IDS), prices_usd_per_million_tokens=dict(models=json.loads(json.dumps(RATES))))


def body(text="yes", finish="stop", usage=True):
    data = {"choices": [{"finish_reason": finish, "message": {"content": text}}]}
    if usage:
        data["usage"] = {"prompt_tokens": 20, "completion_tokens": 5}
    return json.dumps(data).encode()


@pytest.fixture
def env(monkeypatch):
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "THRIFT_BACKEND"):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


@pytest.fixture
def openai_http(monkeypatch):
    """Answers every OpenAI request with `responder(n)`; records (url, body, timeout)."""
    seen = []
    state = {"responder": lambda n: body()}

    def send(request, timeout):
        seen.append((request.full_url, json.loads(request.data) if request.data else None, timeout))
        return io.BytesIO(state["responder"](len(seen)))
    monkeypatch.setattr("urllib.request.urlopen", send)
    return seen, state


def fake_codex(monkeypatch, stdout="", code=0, seen=None, login="Logged in using ChatGPT"):
    import thrift_router.guests as guests
    monkeypatch.setattr(guests, "find_codex", lambda: "codex")

    def run(cmd, **kw):
        if seen is not None:
            seen.append({"cmd": cmd, **kw})
        if cmd[1:3] == ["login", "status"]:
            return NS(returncode=0, stdout=login, stderr="")
        return NS(returncode=code, stdout=stdout, stderr="")
    monkeypatch.setattr(subprocess, "run", run)


def codex_stream(text="4", usage=True):
    events = [{"type": "thread.started"}, {"type": "turn.started"},
              {"type": "item.completed", "item": {"type": "agent_message", "text": text}}]
    if usage:
        events.append({"type": "turn.completed",
                       "usage": {"input_tokens": 120, "cached_input_tokens": 20, "output_tokens": 30}})
    return "\n".join(json.dumps(e) for e in events)


def calls():
    return [e for e in ledger.read_all() if e.get("kind") == "call"]


# ===================================================================== part 1: account combinations

def test_claude_only_needs_no_openai_account(env):
    env.setenv("ANTHROPIC_API_KEY", "claude-only")
    t = Thrift(client=DemoClient())
    assert t.backend == "api" and "sonnet" in t.models
    t.ask("What is 2 + 2?", try_once=True, model="haiku")
    assert all(not str(c["model_id"]).startswith("gpt-") for c in calls())


def test_openai_only_needs_no_claude_account(env, openai_http):
    seen, _ = openai_http
    env.setenv("OPENAI_API_KEY", "fake")
    t = Thrift(backend="openai", config=gpt_config())
    t.ask("hello", try_once=True, model="gpt-small")
    assert [u for u, _, _ in seen] == ["https://api.openai.com/v1/chat/completions"]
    assert seen[0][1]["store"] is False


def test_with_both_keys_claude_stays_the_default_and_openai_is_explicit(env, openai_http):
    env.setenv("ANTHROPIC_API_KEY", "x")
    env.setenv("OPENAI_API_KEY", "fake")
    assert Thrift(client=DemoClient()).backend == "api"
    assert Thrift(backend="openai", config=gpt_config()).backend == "openai"


def test_an_explicit_claude_subscription_ignores_an_openai_key(env):
    env.setenv("OPENAI_API_KEY", "fake")
    client = DemoClient()
    client.backend = "claude-code"  # stands in for the Claude Code client
    t = Thrift(backend="claude-code", client=client)
    assert t.backend == "claude-code"


def test_codex_uses_the_chatgpt_sign_in_without_api_keys(env, monkeypatch):
    env.setenv("OPENAI_API_KEY", "must-not-reach-codex")
    seen = []
    fake_codex(monkeypatch, codex_stream(), seen=seen)
    t = Thrift(backend="codex")
    t.ask("2+2?", try_once=True, model="codex-default")
    run = [s for s in seen if s["cmd"][1] == "exec"][0]
    assert "OPENAI_API_KEY" not in run["env"] and run["cmd"][-1] == "-" and "read-only" in run["cmd"]
    assert calls()[-1]["backend"] == "codex" and calls()[-1]["cost_usd"] == 0.0


def test_codex_refuses_an_api_key_sign_in(env, monkeypatch):
    fake_codex(monkeypatch, login="Logged in using an API key - sk-****")
    with pytest.raises(ValueError, match="ChatGPT sign-in"):
        Thrift(backend="codex")


def test_neither_account_sends_nothing(env):
    from thrift_router.core import NoApiKey
    with pytest.raises((NoApiKey, ValueError)):
        Thrift()


def test_a_failed_openai_request_is_never_retried_on_claude(env, monkeypatch):
    import urllib.error
    env.setenv("OPENAI_API_KEY", "fake")
    env.setenv("ANTHROPIC_API_KEY", "x")

    def refuse(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 400, "bad", {}, None)
    monkeypatch.setattr("urllib.request.urlopen", refuse)
    t = Thrift(backend="openai", config=gpt_config())
    with pytest.raises(Exception):
        t.ask("hello", try_once=True, model="gpt-small")
    assert not calls()  # refused before any answer; no Claude call happened
    assert [e["status"] for e in ledger.read_all() if e.get("kind") == "settle"] == ["released"]


def test_cross_provider_benchmark_shares_one_cap(env, monkeypatch, tmp_path):
    import thrift_router.core as core
    import thrift_router.providers as providers
    env.setenv("ANTHROPIC_API_KEY", "x")
    env.setenv("OPENAI_API_KEY", "fake")
    monkeypatch.setattr("urllib.request.urlopen", lambda r, timeout: io.BytesIO(body()))
    real = core.Thrift

    def make(backend=None, **kw):
        return real(backend="openai", config=gpt_config()) if backend == "openai" else real(client=DemoClient(), **kw)
    monkeypatch.setattr(core, "Thrift", make)
    runner, spec = providers.comparison(real(client=DemoClient()), benchmark.load_spec(benchmark.example_path("invoices")),
                                        "both")
    spec.update(inputs=[dict(id=str(i), prompt="OK?", expected="yes") for i in range(3)], schema=None,
                required_checks=["expected"])
    report, _ = benchmark.run_benchmark(spec, thrift=runner, max_usd=0.0005, out=tmp_path / "b", on_event=lambda m: None)
    assert report["stopped"] and sum(c["cost_usd"] or 0 for c in calls()) <= 0.0005


# ===================================================================== part 2: confirmed issues



def test_h1_no_paid_provider_is_chosen_without_an_explicit_choice(env, openai_http):
    env.setenv("OPENAI_API_KEY", "set-for-another-tool")
    with pytest.raises(ValueError):
        Thrift(config=gpt_config())  # expected: ask which provider to use, never default to a paid one


def test_h2_incomplete_answer_moves_up_the_route(env, openai_http):
    seen, state = openai_http
    env.setenv("OPENAI_API_KEY", "fake")
    state["responder"] = lambda n: body("", finish="length") if n <= 2 else body("a full answer")
    result = Thrift(backend="openai", config=gpt_config()).ask("Write a long essay")
    assert result.answer and seen[-1][1]["model"] == "gpt-large"


def test_h3_incomplete_answer_is_a_failed_row_in_a_benchmark(env, openai_http, tmp_path):
    seen, state = openai_http
    env.setenv("OPENAI_API_KEY", "fake")
    state["responder"] = lambda n: body("", finish="length") if n == 2 else body("yes")
    spec = benchmark.load_spec(benchmark.example_path("invoices"))
    spec.update(inputs=[dict(id=str(i), prompt="OK?", expected="yes") for i in range(3)], schema=None,
                required_checks=["expected"], baseline=dict(model="gpt-large"), strategies=["baseline", "gpt-small"])
    report, _ = benchmark.run_benchmark(spec, thrift=Thrift(backend="openai", config=gpt_config()),
                                        out=tmp_path / "run", on_event=lambda m: None)
    assert not report["unknown_outcomes"]


def _batch_http(monkeypatch, status, rows):
    def send(request, timeout):
        url = request.full_url
        if url.endswith("/files"):
            return io.BytesIO(b'{"id": "file-in"}')
        if url.endswith("/batches"):
            return io.BytesIO(b'{"id": "batch_1"}')
        if url.endswith("/batches/batch_1"):
            return io.BytesIO(json.dumps({"id": "batch_1", "status": status,
                                          "output_file_id": "file-out" if rows else None}).encode())
        return io.BytesIO("\n".join(json.dumps(r) for r in rows).encode())
    monkeypatch.setattr("urllib.request.urlopen", send)


@pytest.mark.parametrize("status", ["expired", "cancelled", "failed"])
def test_h4_a_batch_that_ended_early_is_collected_and_the_rest_released(env, monkeypatch, tmp_path, status):
    env.setenv("OPENAI_API_KEY", "fake")
    _batch_http(monkeypatch, "in_progress", [])
    t = Thrift(backend="openai", config=gpt_config())
    batch_id = t.batch_submit(["a", "b"], step=1)
    record = json.loads(next((paths.data_dir() / "batches").glob("*.json")).read_text(encoding="utf-8"))
    first = next(iter(record["items"]))
    rows = [] if status == "failed" else [{"custom_id": first, "response": {"status_code": 200, "body": {
        "model": "gpt-small", "usage": {"prompt_tokens": 10, "completion_tokens": 2},
        "choices": [{"finish_reason": "stop", "message": {"content": "fine"}}]}}}]
    _batch_http(monkeypatch, status, rows)
    Thrift(backend="openai", config=gpt_config()).batch_collect(record.get("id") or batch_id, out_dir=tmp_path / "o")
    assert not ledger.held_reservations()


def test_h5_codex_run_without_usage_is_not_counted_as_zero(env, monkeypatch):
    fake_codex(monkeypatch, codex_stream(usage=False))
    t = Thrift(backend="codex")
    t.ask("2+2?", try_once=True, model="codex-default")
    assert t.subscription_tokens_today() > 0


def test_h6_codex_runs_hermetically(env, monkeypatch):
    seen = []
    fake_codex(monkeypatch, codex_stream(), seen=seen)
    Thrift(backend="codex").ask("2+2?", try_once=True, model="codex-default")
    cmd = [s for s in seen if s["cmd"][1] == "exec"][0]["cmd"]
    assert {"--ephemeral", "--ignore-user-config", "--ignore-rules"} <= set(cmd)


def test_h7_long_context_input_cannot_be_reserved_at_the_flat_rate(env, openai_http):
    env.setenv("OPENAI_API_KEY", "fake")
    t = Thrift(backend="openai", config=gpt_config())
    with pytest.raises(CannotEnforceBudget):
        t.ask("x " * 600_000, try_once=True, model="gpt-small", max_usd=50)


def test_m1_openai_honours_the_time_limit(env, openai_http):
    seen, _ = openai_http
    env.setenv("OPENAI_API_KEY", "fake")
    t = Thrift(backend="openai", config=gpt_config())
    op = t._start_op("probe")
    t._call(op, t.ladder[0], 50, "s", [{"role": "user", "content": "hi"}], "answer", 1, "probe", False, timeout=5)
    assert seen[0][2] == 5


def test_m2_plan_runs_are_not_unknown_dollar_costs(env, monkeypatch):
    fake_codex(monkeypatch)

    def timeout(cmd, **kw):
        if cmd[1:3] == ["login", "status"]:
            return NS(returncode=0, stdout="Logged in using ChatGPT", stderr="")
        raise subprocess.TimeoutExpired(cmd, 1)
    monkeypatch.setattr(subprocess, "run", timeout)
    t = Thrift(backend="codex")
    with pytest.raises(Exception):
        t.ask("2+2?", try_once=True, model="codex-default")
    data = ledger.report_data({"_version": "x", "models": {}}, {}, 1)
    assert data["unknown_cost_calls"] == 0 and data["providers"]["OpenAI"]["unknown"] == 0


def test_m3_playbook_notes_need_their_own_consent_for_openai(env, openai_http, tmp_path):
    from thrift_router import playbook
    seen, _ = openai_http
    env.setenv("OPENAI_API_KEY", "fake")
    cfg = gpt_config()
    cfg["playbook"] = {"enabled": True, "path": str(tmp_path / "pb"), "max_notes": 3}
    playbook.init(tmp_path / "pb") if hasattr(playbook, "init") else None
    notes = tmp_path / "pb" / "notes"
    notes.mkdir(parents=True, exist_ok=True)
    (notes / "salary.md").write_text("# Salary\nMy salary review is confidential.\n", encoding="utf-8")
    Thrift(backend="openai", config=cfg).ask("salary review", try_once=True, model="gpt-small")
    sent = json.dumps(seen[-1][1])
    assert "confidential" not in sent


@pytest.mark.parametrize("details", [[], "", False, {"cache_write_tokens": False}])
def test_malformed_cache_breakdown_keeps_money_held(env, openai_http, details):
    env.setenv("OPENAI_API_KEY", "fake")
    data = json.loads(body())
    data["usage"]["prompt_tokens_details"] = details
    openai_http[1]["responder"] = lambda _: json.dumps(data).encode()
    t = Thrift(backend="openai", config=gpt_config())
    result = t.ask("offline fixture", model="gpt-small", try_once=True)
    assert result.answer and len(openai_http[0]) == 1
    rows = ledger.read_all()
    assert [e["cost_usd"] for e in rows if e["kind"] == "call"] == [None]
    assert ledger.spend_summary()["today"] == ledger.held_reservations()[0]["amount_usd"] > 0


def test_openai_and_claude_batches_compete_for_one_budget(env, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from thrift_router import BudgetExceeded
    from thrift_router.accounting import Budget

    env.setenv("OPENAI_API_KEY", "fake")
    _batch_http(monkeypatch, "in_progress", [])
    routers = [Thrift(client=DemoClient()), Thrift(backend="openai", config=gpt_config())]
    amounts = {}
    ready = Barrier(2)
    reserve = Budget.reserve

    def arrive(budget, op, amount, *args, **kwargs):
        amounts[op.op_id] = amount
        ready.wait(5)
        budget.cfg["daily_usd"] = max(amounts.values())
        return reserve(budget, op, amount, *args, **kwargs)

    monkeypatch.setattr(Budget, "reserve", arrive)

    def submit(t):
        try:
            return t.batch_submit(["offline fixture"], step=1)
        except BudgetExceeded:
            return None

    with ThreadPoolExecutor(2) as pool:
        batches = list(pool.map(submit, routers))
    assert batches.count(None) == 1
    rows = ledger.read_all()
    assert len([e for e in rows if e["kind"] == "batch_submission"]) == 1
    holds = [e for e in rows if e["kind"] == "reserve"]
    assert len(holds) == 1 and ledger.spend_summary()["today"] == holds[0]["amount_usd"] > 0


def test_ambiguous_batch_error_keeps_its_reservation(env, monkeypatch, tmp_path):
    env.setenv("OPENAI_API_KEY", "fake")
    _batch_http(monkeypatch, "in_progress", [])
    t = Thrift(backend="openai", config=gpt_config())
    batch = t.batch_submit(["offline fixture"], step=1)
    record = json.loads((paths.data_dir() / "batches" / f"{batch}.json").read_text())
    _batch_http(monkeypatch, "completed", [{"custom_id": next(iter(record["items"])),
                "response": {"status_code": 500, "body": {"error": {"message": "server error"}}}}])
    with pytest.raises(ValueError, match="Ambiguous"):
        t.batch_collect(batch, tmp_path)
    assert ledger.spend_summary()["today"] == record["reserved_usd"] > 0
    assert not any(e["kind"] in ("call", "settle") for e in ledger.read_all())
