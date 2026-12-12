import io
import json

import pytest

from thrift_router import BudgetExceeded, Thrift, benchmark, ledger
from thrift_router.demo_client import DemoClient


@pytest.fixture
def gpt(monkeypatch):
    calls = []

    def send(request, timeout):
        assert request.full_url == "https://api.openai.com/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer fake"
        calls.append(json.loads(request.data))
        return io.BytesIO(json.dumps({
            "usage": {"prompt_tokens": 20, "completion_tokens": 5, "prompt_tokens_details": {"cached_tokens": 10}},
            "choices": [{"finish_reason": "stop", "message": {"content": "yes"}}]
        }).encode())

    monkeypatch.setattr("urllib.request.urlopen", send)
    ids = ["gpt-small", "gpt-large"]
    rates = {mid: dict(input=i, output=2*i, cache_read_multiplier=0.5) for i, mid in enumerate(ids, 1)}
    config = dict(openai_models=ids, prices_usd_per_million_tokens=dict(models=rates))
    return Thrift(backend="openai", api_key="fake", config=config), calls


def test_text_and_isolation(gpt):
    t, calls = gpt
    result = t.ask("hello", try_once=True, model="gpt-small")
    assert result.backend == "openai"
    assert calls[0]["messages"][-1]["content"] == "hello"
    assert [c["cost_usd"] for c in ledger.read_all() if c["kind"] == "call"] == [0.000025]
    with pytest.raises(BudgetExceeded):
        t.ask("hello", try_once=True, model="gpt-small", max_usd=0.000001)
    with pytest.raises(ValueError):
        t.ask("hello", try_once=True, model="claude-test")
    claude = Thrift(client=DemoClient())
    assert claude.backend == "api"
    assert "sonnet" in claude.models
    with pytest.raises(ValueError):
        claude.ask("hello", try_once=True, model="gpt-small")
    assert len(calls) == 1


def test_benchmark(gpt, tmp_path):
    t, calls = gpt
    spec = benchmark.load_spec(benchmark.example_path("invoices"))
    spec.update(inputs=[dict(id=str(i), prompt="OK?", expected="yes") for i in range(3)],
                schema=None, required_checks=["expected"], baseline=dict(model="gpt-large"),
                strategies=["baseline", "gpt-small"])
    report, _ = benchmark.run_benchmark(spec, thrift=t, out=tmp_path / "run")
    assert len(calls) == 6
    assert report["recommendation"]["strategy"] == "gpt-small"


def test_route_and_saved_workload(gpt):
    t, calls = gpt
    t.ask("hello")
    assert [c["model"] for c in calls][:2] == ["gpt-small", "gpt-small"]
    t.config.setdefault("workloads", {})["answer"] = dict(route=[dict(model="gpt-large")])
    t.ask("hello", workload="answer", try_once=True)
    assert calls[-1]["model"] == "gpt-large"
    with pytest.raises(ValueError, match="batches"):
        t.batch_submit(["hello"])


def test_missing_prices_and_keys(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "claude-only")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    config = dict(openai_models=["gpt-test"])
    with pytest.raises(ValueError, match="tariff"):
        Thrift(backend="openai", config=config)
    config["prices_usd_per_million_tokens"] = dict(models={
        "gpt-test": dict(input=1, output=2, cache_read_multiplier=1)})
    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        Thrift(backend="openai", config=config)


def test_claude_spec_stops_before_any_spend(gpt, tmp_path):
    t, calls = gpt
    with pytest.raises(ValueError, match="configured GPT"):
        benchmark.run_benchmark(benchmark.load_spec(benchmark.example_path("invoices")),
                                thrift=t, out=tmp_path / "run")
    assert not calls


def test_auto_selection_and_price_updates(tmp_path, monkeypatch):
    from thrift_router import paths, providers
    monkeypatch.delenv("THRIFT_BACKEND", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "fake")
    original = paths.load_config()["prices_usd_per_million_tokens"]["models"]
    table = tmp_path / "prices.json"
    table.write_text(json.dumps(dict(version="test", models={
        "gpt-mini": dict(input=1, output=2, cache_read_multiplier=0.5)})))
    providers.import_prices(table)
    from thrift_router.core import NoApiKey
    with pytest.raises(NoApiKey):  # an OpenAI key alone never selects the paid OpenAI API (review H1)
        Thrift()
    providers.use("openai")        # an explicit, saved choice does
    t = Thrift()
    assert t.backend == "openai" and t.prices["_version"] == "test"
    assert all(t.prices["models"][mid] == price for mid, price in original.items())
    assert Thrift(demo=True).backend == "api"
    providers.use("none")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "claude")
    assert providers.choose(None, None, None, False) == "api"
    assert Thrift(backend="openai").backend == "openai"
    monkeypatch.delenv("OPENAI_API_KEY")
    assert providers.choose(None, None, None, False) == "api"
    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        Thrift(backend="openai")


def test_no_mixed_fallback(gpt, monkeypatch):
    from thrift_router.providers import comparison
    t, calls = gpt
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    with pytest.raises(ValueError, match="missing"):
        comparison(t, {}, "both")
    assert not calls


def test_cross_provider_budget_and_history(gpt, monkeypatch, tmp_path):
    from thrift_router import providers, core
    other, calls = gpt
    claude = Thrift(client=DemoClient())
    monkeypatch.setenv("OPENAI_API_KEY", "fake")
    monkeypatch.setattr(core, "Thrift", lambda backend: other)
    runner, spec = providers.comparison(claude, dict(inputs=[dict(id=str(i), prompt="OK?", expected="yes")
                                                             for i in range(3)], max_tokens=50), "both")
    assert "gpt-small" not in claude.models
    report, _ = benchmark.run_benchmark(spec, thrift=runner, out=tmp_path / "mixed")
    assert report["sample_size"] == 3 and len(calls) == 6
    assert set(runner.report_data()["providers"]) == {"OpenAI", "Anthropic"}
    assert report["recommendation"]["strategy"] == "gpt-small"
    benchmark.run_benchmark(spec, thrift=runner, max_usd=0.000001, out=tmp_path / "limited")
    assert len(calls) == 6


def test_savings_are_per_accepted_result(gpt, tmp_path):
    t, _ = gpt
    spec = benchmark.load_spec(inputs=[dict(prompt="OK?", expected="yes") for _ in range(3)],
                               baseline=dict(model="gpt-large"), strategies=["baseline", "gpt-small"])
    benchmark.run_benchmark(spec, thrift=t, out=tmp_path / "compare")
    entry, = t.report_data()["savings_history"]
    assert entry["shared"] == 3 and entry["unit_usd"] == .000025


def test_codex_only(monkeypatch):
    from types import SimpleNamespace
    from thrift_router import guests
    monkeypatch.setattr(guests, "find_codex", lambda: "codex")
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-be-used")

    def run(cmd, **kwargs):
        assert "OPENAI_API_KEY" not in kwargs["env"]
        if "login" in cmd:
            return SimpleNamespace(returncode=0, stdout="", stderr="Logged in using ChatGPT")
        assert "exec" in cmd and "read-only" in cmd
        return SimpleNamespace(returncode=0, stdout=json.dumps(
            dict(type="item.completed", item=dict(type="agent_message", text="ok"))))

    monkeypatch.setattr(guests.subprocess, "run", run)
    result = Thrift(backend="codex").ask("Hi", try_once=True, model="codex-default")
    assert result.answer == "ok" and result.cost_usd == 0 and result.backend == "codex"


def test_files_and_native_batch(gpt, tmp_path, monkeypatch):
    t, calls = gpt
    path = tmp_path / "input.txt"
    path.write_text("Text from the attachment")
    t.ask("Read this", files=[path], try_once=True, model="gpt-small")
    assert path.read_text() in calls[0]["messages"][-1]["content"]
    rate = t.prices["models"]["gpt-small"]
    rate["batch"] = dict(input=1, output=2, cache_read_multiplier=1)
    submitted = []

    def request(endpoint, body=None, mime=None, lines=False):
        if endpoint == "models":
            return dict(data=[dict(id="gpt-small"), dict(id="audio-other")])
        if endpoint == "files":
            assert b'item-0001' in body and b'gpt-small' in body
            return dict(id="file-test")
        if endpoint == "batches":
            submitted.append(body)
            return dict(id="batch_test")
        if endpoint == "batches/batch_test":
            return dict(status="completed", output_file_id="file-result")
        assert endpoint == "files/file-result/content" and lines
        result = dict(model="gpt-small", usage=dict(prompt_tokens=20, completion_tokens=5),
                      choices=[dict(finish_reason="stop", message=dict(content="yes"))])
        return [dict(custom_id="item-0001", response=dict(status_code=200, body=result))]

    monkeypatch.setattr(t.client, "request", request)
    assert t.client.models() == ["gpt-small"]
    batch = t.batch_submit(["hello"], step=1)
    assert t.batch_collect(batch, tmp_path)[0]["cost_usd"] == .00003
    assert not t.batch_collect(batch, tmp_path)[0]["newly_recorded"]
    assert len(submitted) == 1


def test_claude_only_rejects_mixed_spec_before_spending(tmp_path):
    t = Thrift(client=DemoClient())
    spec = benchmark.load_spec(inputs=[dict(prompt="Hi")], baseline=dict(model="sonnet"),
                               strategies=["baseline", "gpt-small"])
    with pytest.raises(ValueError, match="--providers both"):
        benchmark.run_benchmark(spec, thrift=t, out=tmp_path / "run")
    assert not any(e["kind"] == "call" for e in ledger.read_all())


def test_gpt_lost_response_never_retries_or_falls_back(gpt, monkeypatch):
    t, _ = gpt
    sent = []

    def timeout(*args, **kwargs):
        sent.append(True)
        raise TimeoutError()

    monkeypatch.setattr("urllib.request.urlopen", timeout)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "unused")
    with pytest.raises(TimeoutError):
        t.ask("Hi", try_once=True, model="gpt-small")
    assert len(sent) == 1
    assert ledger.held_reservations()


def test_codex_rejects_api_sign_in(monkeypatch):
    from types import SimpleNamespace
    from thrift_router import guests
    monkeypatch.setattr(guests, "find_codex", lambda: "codex")
    monkeypatch.setattr(guests.subprocess, "run", lambda *a, **k: SimpleNamespace(
        returncode=0, stdout="Logged in using an API key", stderr=""))
    with pytest.raises(ValueError, match="ChatGPT sign-in"):
        Thrift(backend="codex")


def test_unsupported_attachment_stops_before_classification(gpt, tmp_path):
    t, calls = gpt
    pdf = tmp_path / "invoice.pdf"
    pdf.write_bytes(b"pdf")
    with pytest.raises(ValueError, match="DOCX"):
        t.ask("Hi", files=[pdf])
    assert not calls
