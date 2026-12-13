"""Independent review of the 0.28.0b5 candidate: regression tests for the findings (see STABILISATION_REPORT.md).

Simulated providers only: nothing is sent and nothing is charged. Each test reads the ledger on disk."""

import io
import json

import pytest

from thrift_router import Thrift, guests, ledger, nexus, paths
from thrift_router.accounting import Budget, Operation
from thrift_router.demo_client import DemoClient

IDS = ["gpt-small", "gpt-large"]


def gpt_config():
    rates = {mid: dict(input=i, output=2 * i, cache_read_multiplier=0.5,
                       batch=dict(input=i / 2, output=i, cache_read_multiplier=0.5)) for i, mid in enumerate(IDS, 1)}
    return dict(openai_models=list(IDS), prices_usd_per_million_tokens=dict(models=rates))


@pytest.fixture
def env(monkeypatch):
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "THRIFT_BACKEND"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "fake")
    return monkeypatch


def batch_http(monkeypatch, status, files):
    """An OpenAI batch whose output and error files hold the given rows."""
    def send(request, timeout):
        url = request.full_url
        if url.endswith("/files"):
            return io.BytesIO(b'{"id": "file-in"}')
        if url.endswith("/batches"):
            return io.BytesIO(b'{"id": "batch_1"}')
        if url.endswith("/batches/batch_1"):
            return io.BytesIO(json.dumps({"id": "batch_1", "status": status,
                                          "output_file_id": "file-out" if files.get("out") else None,
                                          "error_file_id": "file-err" if files.get("err") else None}).encode())
        rows = files["err"] if "file-err" in url else files.get("out", [])
        return io.BytesIO("\n".join(json.dumps(r) for r in rows).encode())
    monkeypatch.setattr("urllib.request.urlopen", send)


def good(custom_id):
    return {"custom_id": custom_id, "response": {"status_code": 200, "body": {
        "model": "gpt-small", "choices": [{"finish_reason": "stop", "message": {"content": "ok"}}],
        "usage": {"prompt_tokens": 20, "completion_tokens": 5}}}}


@pytest.mark.parametrize("status,code", [("expired", "batch_expired"), ("cancelled", "batch_cancelled")])
def test_requests_openai_lists_as_never_run_do_not_block_an_ended_batch(env, monkeypatch, tmp_path, status, code):
    """R1: OpenAI's error file lists requests it never ran with `response: null` and a batch-level error code.
    The candidate called every such row ambiguous, so an expired or cancelled batch could never be collected."""
    batch_http(monkeypatch, "in_progress", {})
    t = Thrift(backend="openai", config=gpt_config())
    batch = t.batch_submit(["one", "two"], step=1)
    record = json.loads((paths.data_dir() / "batches" / f"{batch}.json").read_text(encoding="utf-8"))
    first, second = list(record["items"])
    batch_http(monkeypatch, status, {"out": [good(first)], "err": [
        {"custom_id": second, "response": None, "error": {"code": code, "message": "not run"}}]})
    rows = t.batch_collect(batch, tmp_path)
    assert sorted(r["status"] != "failed" for r in rows) == [False, True]
    calls = [e for e in ledger.read_all() if e["kind"] == "call"]
    assert len(calls) == 2 and sorted(c["cost_usd"] > 0 for c in calls) == [False, True]
    assert not ledger.held_reservations()
    assert ledger.spend_summary()["today"] == pytest.approx(sum(c["cost_usd"] for c in calls))


@pytest.mark.parametrize("row", [
    {"response": None, "error": {"code": "server_error", "message": "x"}},
    {"response": None, "error": None},
    {"response": {"status_code": 500, "body": {"error": {"message": "x"}}}, "error": {"code": "batch_expired"}},
])
def test_other_rows_without_an_answer_still_keep_the_hold(env, monkeypatch, tmp_path, row):
    batch_http(monkeypatch, "in_progress", {})
    t = Thrift(backend="openai", config=gpt_config())
    batch = t.batch_submit(["one"], step=1)
    record = json.loads((paths.data_dir() / "batches" / f"{batch}.json").read_text(encoding="utf-8"))
    batch_http(monkeypatch, "expired", {"err": [{"custom_id": next(iter(record["items"])), **row}]})
    with pytest.raises(ValueError, match="Ambiguous"):
        t.batch_collect(batch, tmp_path)
    assert ledger.spend_summary()["today"] == record["reserved_usd"] > 0
    assert not any(e["kind"] in ("call", "settle") for e in ledger.read_all())


def test_a_guest_task_that_never_finished_still_shows_how_it_was_billed(monkeypatch):
    """R2: billing was stored only when a task finished, so a failed or interrupted ChatGPT task in a new run was
    reported as 'billing unknown' although Thrift knew which sign-in or key it had used."""
    guests.enable("chatgpt", "codex")
    t = Thrift(client=DemoClient())

    def lost(*a, **k):
        raise guests.GuestError("fixture: lost", charged=True, lost=True)
    monkeypatch.setattr(guests, "call", lost)
    w = nexus.run(t, "Write a function", mode="review", with_guests=["chatgpt"], say=lambda *_: None)
    assert w["status"] == "paused"
    saved = json.loads((nexus.folder() / w["run_id"] / "workspace.json").read_text(encoding="utf-8"))
    review = next(x for x in saved["tasks"] if x["model"] == "chatgpt")
    assert review["status"] == "outcome_unknown" and review["billing"] == "plan"
    guests.enable("chatgpt", "api", model="gpt-small", price_in=1, price_out=2)  # changed afterwards
    v = nexus.view(saved)
    assert [x["billing"] for x in v["tasks"]] == ["api", "plan"]
    assert "both subscription allowance and API billing" in v["plan_note"]


def test_an_interrupted_reservation_can_be_cleared_after_it_is_checked():
    """R3: holds now count until they are settled, however old. A call interrupted before any settlement was
    written must therefore be listed and be settleable, or it would reduce the budget for ever."""
    b = Budget({"budget": {"daily_usd": 1}}, ledger.Books(ledger.LIVE_LEDGER))
    res = b.reserve(Operation("ask"), 0.4, "fixture")  # the process stopped here: no settlement at all
    assert [h["res_id"] for h in ledger.held_reservations()] == [res]
    assert ledger.spend_summary()["today"] == 0.4
    b.reconcile(res, 0.0, "provider usage page: the request never arrived")
    assert not ledger.held_reservations() and ledger.spend_summary()["today"] == 0.0


# Found in the first live run (13 December 2026)

def _refusal(code, body):
    import urllib.error
    return urllib.error.HTTPError("https://api.openai.com/v1/chat/completions", code, "Too Many Requests", {},
                                  io.BytesIO(json.dumps(body).encode()))


def test_a_refused_openai_call_says_why_without_a_traceback(env, monkeypatch, capsys):
    """Live: OpenAI answered 429 and the command ended in a traceback that hid OpenAI's reason."""
    from thrift_router import cli, providers
    def send(request, timeout):
        raise _refusal(429, {"error": {"code": "insufficient_quota", "message": "You exceeded your current quota."}})
    monkeypatch.setattr("urllib.request.urlopen", send)
    paths.atomic_write_text(paths.user_config_file(), json.dumps(gpt_config()))
    monkeypatch.setenv("THRIFT_BACKEND", "openai")  # restored after the test, unlike the --backend flag
    with pytest.raises(SystemExit) as stop:
        cli.main(["--try-once", "--model", "gpt-small", "What is 2+2?"])
    text = str(stop.value)
    assert "429" in text and "insufficient_quota" in text and "exceeded your current quota" in text
    assert "Nothing was charged" in text and "Traceback" not in text and "fake" not in text
    rows = ledger.read_all()
    assert [e["status"] for e in rows if e["kind"] == "settle"] == ["released"]
    assert ledger.spend_summary()["today"] == 0 and not ledger.held_reservations()
    del providers


def test_a_server_error_is_reported_as_possibly_charged_and_stays_held(env, monkeypatch):
    from thrift_router import cli
    def send(request, timeout):
        raise _refusal(500, {"error": {"message": "server error"}})
    monkeypatch.setattr("urllib.request.urlopen", send)
    paths.atomic_write_text(paths.user_config_file(), json.dumps(gpt_config()))
    monkeypatch.setenv("THRIFT_BACKEND", "openai")  # restored after the test, unlike the --backend flag
    with pytest.raises(SystemExit) as stop:
        cli.main(["--try-once", "--model", "gpt-small", "What is 2+2?"])
    assert "stays held" in str(stop.value) and "Nothing was charged" not in str(stop.value)
    assert ledger.spend_summary()["today"] > 0 and len(ledger.held_reservations()) == 1


def test_codex_never_waits_for_an_approval_nobody_can_give():
    """Live: a Codex review stopped with code 1 because it asked for approval to run a command."""
    cmd = guests.codex_command()
    assert cmd[cmd.index("--config") + 1] == 'approval_policy="never"' and "read-only" in cmd and cmd[-1] == "-"


def test_the_report_never_shows_an_unmeasured_run_as_zero_tokens():
    """Live: a lost Codex run appeared as '1 call  0 tokens'."""
    ledger.write({"kind": "call", "call_id": "c1", "role": "nexus-review", "model_id": "codex-default",
                  "model_name": "ChatGPT (via Codex)", "backend": "codex", "cost_usd": 0.0, "usage_unknown": True,
                  "outcome": "lost", "line": "chatgpt"})
    t = Thrift(client=DemoClient())
    text = ledger.build_report(t.prices, t.config["budget"])
    assert "0 tokens  + 1 run with usage unknown" in text


def test_codex_reason_is_read_from_its_own_events():
    """Live finding: a ChatGPT usage limit ended Codex with code 1 and nothing on stderr, so Thrift said
    "no message". Codex gives its reason as a JSON event; Thrift now shows it."""
    from thrift_router import guests
    out = ('{"type":"thread.started","thread_id":"t"}\n{"type":"turn.started"}\n'
           '{"type":"error","message":"You have hit your usage limit.\\nTry again at 08:00."}\n'
           '{"type":"turn.failed","error":{"message":"You have hit your usage limit."}}')
    seen = guests.parse_codex(out)
    assert seen["error"] == "You have hit your usage limit." and seen["dispatched"] and seen["usage"] is None
    assert guests.parse_codex('{"type":"turn.started"}')["error"] is None
    assert guests.parse_codex('{"type":"error","message":42}')["error"] is None
