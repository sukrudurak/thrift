"""Fixes for the OpenAI integration review (docs/OPENAI_INTEGRATION_REVIEW.md, 0.28.0b2).

The scenario tests in test_openai_review.py cover the high findings end to end. These cover the smaller
behaviours added with the fixes. Nothing is sent: urllib and subprocess are replaced.
"""

import io
import json
import subprocess
from types import SimpleNamespace as NS

import pytest

from thrift_router import Thrift, guests, ledger, memory, openai_api, paths, providers
from thrift_router.accounting import BudgetExceeded, CannotEnforceBudget

IDS = ["gpt-small", "gpt-large"]


def rates(**extra):
    return {mid: dict(input=i, output=2 * i, cache_read_multiplier=0.5, **extra) for i, mid in enumerate(IDS, 1)}


def gpt_config(**extra):
    return dict(openai_models=list(IDS), prices_usd_per_million_tokens=dict(models=rates()), **extra)


def full(cfg):
    """A whole configuration (defaults plus `cfg`), as configure() receives it from the core."""
    return paths.load_config(json.loads(json.dumps(cfg)))


@pytest.fixture
def env(monkeypatch):
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "THRIFT_BACKEND",
                 "OPENAI_ORG_ID", "OPENAI_PROJECT_ID"):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


@pytest.fixture
def http(monkeypatch):
    seen = []
    state = {"reply": lambda req: {"choices": [{"finish_reason": "stop", "message": {"content": "ok"}}],
                                   "usage": {"prompt_tokens": 20, "completion_tokens": 5}}}

    def send(request, timeout):
        seen.append(request)
        reply = state["reply"](request)
        if isinstance(reply, Exception):
            raise reply
        return io.BytesIO(json.dumps(reply).encode())
    monkeypatch.setattr("urllib.request.urlopen", send)
    return seen, state


# Choosing a provider (H1)

def test_a_saved_default_is_used_and_can_be_removed(env):
    env.setenv("OPENAI_API_KEY", "sk-test")
    providers.use("openai")
    assert paths.load_config(None).get("default_backend") == "openai"
    assert Thrift(config=gpt_config()).backend == "openai"
    providers.use("none")
    assert "default_backend" not in paths.load_config(None)


def test_use_refuses_unknown_names(env):
    with pytest.raises(ValueError):
        providers.use("gemini")


def test_an_explicit_backend_beats_the_saved_default(env):
    providers.use("openai")
    assert providers.choose("api", None, None, False, "openai") == "api"
    assert providers.choose(None, None, None, False, None) == "api"


# Model IDs, tariffs and settings (L4, L10, H7, M5)

def test_any_openai_text_model_id_is_accepted_but_not_claude_names():
    cfg = gpt_config()
    cfg["openai_models"] = ["o4-mini", "gpt-large"]
    cfg["prices_usd_per_million_tokens"]["models"]["o4-mini"] = dict(input=1, output=4, cache_read_multiplier=0.25)
    assert list(openai_api.configure(full(cfg))) == ["o4-mini", "gpt-large"]
    bad = gpt_config()
    bad["openai_models"] = ["claude-sonnet"]
    with pytest.raises(ValueError):
        openai_api.configure(full(bad))


def test_model_discovery_skips_models_that_cannot_chat(env, http):
    _, state = http
    state["reply"] = lambda req: {"data": [{"id": i} for i in
                                           ("gpt-x", "o4-mini", "text-embedding-3-small", "whisper-1", "tts-1",
                                            "gpt-image-1", "omni-moderation-latest", "gpt-realtime")]}
    assert openai_api.Client("sk-test").models() == ["gpt-x", "o4-mini"]


def test_importing_a_new_price_table_removes_old_gpt_tariffs(env, tmp_path):
    first = tmp_path / "a.json"
    first.write_text(json.dumps({"version": "1", "models": rates()}))
    providers.import_prices(str(first))
    second = tmp_path / "b.json"
    second.write_text(json.dumps({"version": "2", "models": {"gpt-new": dict(input=1, output=2,
                                                                              cache_read_multiplier=0.5)}}))
    providers.import_prices(str(second))
    cfg = json.loads(paths.user_config_file().read_text())
    assert cfg["openai_models"] == ["gpt-new"]
    assert not set(IDS) & set(cfg["prices_usd_per_million_tokens"]["models"])


def test_long_context_tariff_is_validated():
    cfg = gpt_config()
    cfg["prices_usd_per_million_tokens"]["models"]["gpt-large"]["long_context"] = {"input": 4}
    with pytest.raises(ValueError, match="above_input_tokens"):
        openai_api.configure(full(cfg))
    cfg["prices_usd_per_million_tokens"]["models"]["gpt-large"]["long_context"] = dict(
        above_input_tokens=272000, input=4, output=9)
    openai_api.configure(full(cfg))


def test_long_input_is_allowed_when_a_long_context_tariff_exists(env, http):
    env.setenv("OPENAI_API_KEY", "sk-test")
    cfg = gpt_config(openai_flat_up_to_tokens=100)
    with pytest.raises(CannotEnforceBudget):
        Thrift(backend="openai", config=json.loads(json.dumps(cfg))).ask("word " * 400, model="gpt-small")
    for mid in IDS:
        cfg["prices_usd_per_million_tokens"]["models"][mid]["long_context"] = dict(
            above_input_tokens=100, input=10, output=20)
    result = Thrift(backend="openai", config=cfg).ask("word " * 400, model="gpt-small")
    assert result.answer == "ok"


def test_reasoning_effort_goes_into_the_request_and_is_validated(env, http):
    seen, _ = http
    env.setenv("OPENAI_API_KEY", "sk-test")
    Thrift(backend="openai", config=gpt_config(openai_reasoning_effort={"gpt-small": "low"})).ask(
        "hi", model="gpt-small")
    assert json.loads(seen[-1].data)["reasoning_effort"] == "low"
    assert "reasoning_effort" not in openai_api.Client.payload(model="m", system="", messages=[], max_tokens=5)
    with pytest.raises(ValueError):
        openai_api.configure(full(gpt_config(openai_reasoning_effort={"gpt-small": "turbo"})))
    with pytest.raises(ValueError):
        openai_api.configure(full(gpt_config(openai_reasoning_effort={"gpt-other": "low"})))


# HTTP details (M1, M6, M7)

def test_organisation_and_project_headers_are_sent_when_set(env, http):
    seen, _ = http
    env.setenv("OPENAI_ORG_ID", "org-1")
    env.setenv("OPENAI_PROJECT_ID", "proj-1")
    openai_api.Client("sk-test").request("models")
    headers = {k.lower(): v for k, v in seen[-1].header_items()}
    assert headers["openai-organization"] == "org-1" and headers["openai-project"] == "proj-1"


@pytest.mark.parametrize("code,refused", [(409, True), (413, True), (415, True), (429, True), (500, False),
                                          (408, False)])
def test_refusals_are_marked_and_server_errors_are_not(env, http, code, refused):
    import urllib.error
    _, state = http
    state["reply"] = lambda req: urllib.error.HTTPError(req.full_url, code, "x", {}, io.BytesIO(b"{}"))
    with pytest.raises(urllib.error.HTTPError) as err:
        openai_api.Client("sk-test").request("chat/completions", {})
    assert (getattr(err.value, "status_code", None) == code) is refused


def test_batch_limits_are_checked_before_anything_is_sent(env, http, monkeypatch):
    seen, _ = http
    monkeypatch.setattr(openai_api, "BATCH_MAX_REQUESTS", 2)
    rows = [dict(custom_id=str(i), params=dict(model="gpt-small", system="", messages=[], max_tokens=5))
            for i in range(3)]
    with pytest.raises(ValueError, match="Nothing was sent"):
        openai_api.Client("sk-test").batches.create(rows)
    monkeypatch.setattr(openai_api, "BATCH_MAX_REQUESTS", 50000)
    monkeypatch.setattr(openai_api, "BATCH_MAX_BYTES", 10)
    with pytest.raises(ValueError, match="200 MB"):
        openai_api.Client("sk-test").batches.create(rows)
    assert seen == []


def test_parse_keeps_an_incomplete_answer_and_refuses_bad_usage():
    out = openai_api.Client.parse({"id": "r1", "choices": [{"finish_reason": "length", "message": {"content": "par"}}],
                                   "usage": {"prompt_tokens": 10, "completion_tokens": 4}}, "gpt-small")
    assert out.incomplete and out.usage is not None
    bad = openai_api.Client.parse({"choices": [{"finish_reason": "stop", "message": {"content": "x"}}],
                                   "usage": {"prompt_tokens": -1, "completion_tokens": 4}}, "gpt-small")
    assert bad.usage is None


# Codex (H6, M8)

def test_codex_env_drops_credentials_and_keeps_system_settings():
    env = guests.codex_env({"PATH": "/bin", "HTTPS_PROXY": "http://p", "COMSPEC": "cmd", "PATHEXT": ".EXE",
                            "OPENAI_API_KEY": "x", "ANTHROPIC_AUTH_TOKEN": "x", "GITHUB_TOKEN": "x",
                            "DB_PASSWORD": "x", "MY_SECRET": "x", "AWS_SECRET_ACCESS_KEY": "x",
                            "AZURE_OPENAI_ENDPOINT": "x"})
    assert set(env) == {"PATH", "HTTPS_PROXY", "COMSPEC", "PATHEXT"}


def test_codex_runs_without_user_settings_or_history():
    cmd = guests.codex_command()
    assert {"--ephemeral", "--ignore-user-config", "--ignore-rules"} <= set(cmd)


def test_an_old_codex_is_refused(monkeypatch):
    monkeypatch.setattr(guests, "find_codex", lambda: "codex")

    def run(cmd, **kw):
        if cmd[1:] == ["--version"]:
            return NS(returncode=0, stdout="codex-cli 0.120.3", stderr="")
        return NS(returncode=0, stdout="Logged in using ChatGPT", stderr="")
    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(ValueError, match="0.122.0"):
        providers.check_codex()


def test_codex_hold_includes_its_own_instructions(env, monkeypatch):
    monkeypatch.setattr(guests, "find_codex", lambda: "codex")
    def run(cmd, **kw):
        if cmd[1:] == ["--version"]:
            return NS(returncode=0, stdout="codex-cli 0.130.0", stderr="")
        if cmd[1:3] == ["login", "status"]:
            return NS(returncode=0, stdout="Logged in using ChatGPT", stderr="")
        events = [{"type": "item.completed", "item": {"type": "agent_message", "text": "4"}},
                  {"type": "turn.completed", "usage": {"input_tokens": 50, "output_tokens": 5}}]
        return NS(returncode=0, stdout="\n".join(json.dumps(e) for e in events), stderr="")
    monkeypatch.setattr(subprocess, "run", run)
    t = Thrift(backend="codex", config=dict(codex_max_tokens_per_day=10_000, codex_overhead_tokens=20_000))
    with pytest.raises(BudgetExceeded, match="token cap"):  # 20,000 held for Codex's own instructions
        t.ask("2+2?", model="codex-default")
    t = Thrift(backend="codex", config=dict(codex_max_tokens_per_day=30_000, codex_overhead_tokens=20_000))
    assert t.ask("2+2?", model="codex-default").answer == "4"


# Notes, memory and savings (M3, L2, M9)

def test_memory_is_not_shared_across_providers_by_default():
    assert memory.provider_of("openai-notes") == "openai" and memory.provider_of("codex-notes") == "openai"
    assert memory.provider_of("notes") == "anthropic"


def _report(shared, gpt=True):
    base = dict(model_ids=["sonnet"], critical_failures=0, accepted=shared, cost_per_accepted_usd=0.02,
                accepted_by_judge=0)
    best = dict(model_ids=["gpt-small"] if gpt else ["haiku"], critical_failures=0, accepted=shared,
                cost_per_accepted_usd=0.01, accepted_by_judge=0)
    return dict(recommendation=dict(strategy="cheap"), comparison=dict(baseline=base, cheap=best),
                unknown_outcomes=0, sample_size=shared, pricing_version="v1")


def test_cross_provider_savings_need_ten_inputs_and_say_where_prices_came_from(env):
    providers.record_savings(_report(9), "r1")
    assert not [e for e in ledger.read_all() if e.get("kind") == "benchmark_savings"]
    providers.record_savings(_report(10), "r2")
    providers.record_savings(_report(3, gpt=False), "r3")
    saved = {e["run_id"]: e for e in ledger.read_all() if e.get("kind") == "benchmark_savings"}
    assert set(saved) == {"r2", "r3"}
    assert saved["r2"]["price_origin"] == "GPT prices you entered" and saved["r2"]["prices"] == "v1"
    assert saved["r3"]["price_origin"] == "Thrift's Claude tariffs"


# Small fixes (L3, L11)

def test_nexus_on_a_gpt_backend_explains_what_to_do(env):
    from thrift_router import nexus
    env.setenv("OPENAI_API_KEY", "sk-test")
    t = Thrift(backend="openai", config=gpt_config())
    with pytest.raises(ValueError, match="--with chatgpt"):
        nexus.Run(t, "goal", mode="auto")


def test_default_model_names_map_to_the_gpt_ladder(env):
    env.setenv("OPENAI_API_KEY", "sk-test")
    t = Thrift(backend="openai", config=gpt_config())
    assert providers.default_model(t, "haiku") == "gpt-small"
    assert providers.default_model(t, "sonnet") == "gpt-large"
    assert providers.default_model(t, "gpt-small") == "gpt-small"


def test_cached_codex_tokens_are_not_counted_twice():
    stream = "\n".join(json.dumps(e) for e in (
        {"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}},
        {"type": "turn.completed", "usage": {"input_tokens": 120, "cached_input_tokens": 20, "output_tokens": 30}}))
    usage = guests.parse_codex(stream)["usage"]
    assert usage == {"input_tokens": 100, "cache_read_input_tokens": 20, "output_tokens": 30}
    odd = stream.replace('"cached_input_tokens": 20', '"cached_input_tokens": 500')
    assert guests.parse_codex(odd)["usage"] is None
