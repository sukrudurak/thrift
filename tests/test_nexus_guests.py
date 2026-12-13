"""Nexus stage B: outside models (ChatGPT) are optional, off by default, private by warning and always accounted."""

import io
import json
import subprocess
import urllib.error
from types import SimpleNamespace as NS

import pytest

from thrift_router import Thrift, guests, ledger, nexus
from thrift_router.accounting import CannotEnforceBudget
from thrift_router.demo_client import DemoClient


def thrift(demo=True):
    return Thrift(client=DemoClient(), demo=demo)


def op_for(t):
    return t._start_op("nexus", cap_usd=1.0)


def codex_out(text, usage=True):
    lines = [json.dumps({"type": "thread.started"}),
             json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": text}})]
    if usage:
        lines.append(json.dumps({"type": "turn.completed",
                                 "usage": {"input_tokens": 120, "cached_input_tokens": 20, "output_tokens": 30}}))
    return "\n".join(lines)


def fake_runner(stdout="", code=0, seen=None, timeout=False):
    def run(cmd, **kw):
        if seen is not None:
            seen.append({"cmd": cmd, **kw})
        if timeout:
            raise subprocess.TimeoutExpired(cmd, kw.get("timeout"))
        return NS(returncode=code, stdout=stdout, stderr="")
    return run


# ---------------------------------------------------------------- off by default, privacy

def test_off_by_default_and_a_run_refuses_it():
    t = thrift()
    assert not guests.enabled("chatgpt", t.config)
    with pytest.raises(ValueError, match="ChatGPT is off"):
        nexus.Run(t, "goal", "review", with_guests=["chatgpt"])


def test_enabling_records_the_privacy_acceptance_and_disable_turns_it_off():
    guests.enable("chatgpt", "codex")
    t = thrift()
    assert guests.enabled("chatgpt", t.config)
    assert t.config["guests"]["chatgpt"]["privacy_accepted_at"]
    guests.disable("chatgpt")
    assert not guests.enabled("chatgpt", thrift().config)


def test_api_needs_a_model_and_prices():
    with pytest.raises(ValueError, match="--model"):
        guests.enable("chatgpt", "api")
    with pytest.raises(ValueError, match="prices"):
        guests.enable("chatgpt", "api", model="some-model")


def test_cli_enable_asks_first_and_changes_nothing_without_a_yes(capsys, monkeypatch):
    from thrift_router import cli
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert cli.nexus_main(["guests", "enable", "chatgpt", "--via", "codex"]) == 1
    out = capsys.readouterr().out
    assert "Privacy" in out and "OpenAI" in out and "Nothing changed" in out
    assert not guests.enabled("chatgpt")


# ---------------------------------------------------------------- Codex (ChatGPT sign-in)

def test_codex_reads_the_prompt_from_stdin_in_an_empty_read_only_folder_without_keys(monkeypatch):
    guests.enable("chatgpt", "codex")
    monkeypatch.setenv("OPENAI_API_KEY", "should-not-pass")
    t = thrift(demo=False)
    seen = []
    text, entry = guests.call(t, op_for(t), "chatgpt", "system", "prompt", 500, "nexus-review",
                              runner=fake_runner(codex_out("PASS"), seen=seen))
    run = seen[0]
    assert text == "PASS" and run["cmd"][-1] == "-" and "read-only" in run["cmd"]
    assert run["input"].endswith("prompt") and "OPENAI_API_KEY" not in run["env"]
    assert entry["backend"] == "codex" and entry["cost_usd"] == 0.0 and entry["provider"] == "openai"
    # Codex's input_tokens (120) include the 20 cached ones: stored apart so the 20 are not counted twice (L8)
    assert entry["input_tokens"] == 100 and entry["cache_read_input_tokens"] == 20 and entry["output_tokens"] == 30


def test_codex_timeout_is_recorded_as_lost_and_never_free():
    guests.enable("chatgpt", "codex")
    t = thrift(demo=False)
    with pytest.raises(guests.GuestError) as err:
        guests.call(t, op_for(t), "chatgpt", "s", "p", 500, "nexus-review", runner=fake_runner(timeout=True))
    assert err.value.lost and err.value.charged
    lost = [e for e in ledger.read_all() if e.get("outcome") == "lost"]
    assert lost and lost[0]["usage_unknown"] is True


def test_codex_partial_stream_then_error_is_unknown_and_keeps_partial_usage():
    """Review M02: a turn had started, so ChatGPT may have done (and counted) work."""
    guests.enable("chatgpt", "codex")
    t = thrift(demo=False)
    stream = "\n".join([json.dumps({"type": "thread.started"}), json.dumps({"type": "turn.started"}),
                        json.dumps({"type": "turn.failed", "usage": {"input_tokens": 50, "output_tokens": 5}})])
    with pytest.raises(guests.GuestError) as err:
        guests.call(t, op_for(t), "chatgpt", "s", "p", 500, "nexus-review", runner=fake_runner(stream, code=1))
    assert err.value.charged and err.value.lost
    row = [e for e in ledger.read_all() if e.get("kind") == "call"][-1]
    assert row["outcome"] == "lost" and row["input_tokens"] == 50 and row["usage_unknown"] is False


def test_codex_failure_without_usage_after_dispatch_is_unknown_not_free():
    guests.enable("chatgpt", "codex")
    t = thrift(demo=False)
    stream = "\n".join([json.dumps({"type": "thread.started"}), json.dumps({"type": "turn.started"})])
    with pytest.raises(guests.GuestError) as err:
        guests.call(t, op_for(t), "chatgpt", "s", "p", 500, "nexus-review", runner=fake_runner(stream, code=1))
    assert err.value.charged and err.value.lost
    row = [e for e in ledger.read_all() if e.get("kind") == "call"][-1]
    assert row["outcome"] == "lost" and row["usage_unknown"] is True


def test_codex_killed_during_generation_is_unknown_even_without_events():
    guests.enable("chatgpt", "codex")
    t = thrift(demo=False)
    with pytest.raises(guests.GuestError) as err:
        guests.call(t, op_for(t), "chatgpt", "s", "p", 500, "nexus-review", runner=fake_runner("", code=-9))
    assert err.value.lost


def test_codex_sign_in_failure_before_dispatch_sends_nothing():
    guests.enable("chatgpt", "codex")
    t = thrift(demo=False)

    def not_signed_in(cmd, **kw):
        from types import SimpleNamespace as NS
        return NS(returncode=1, stdout="", stderr="Error: not logged in. Run `codex login`.")
    with pytest.raises(guests.GuestError) as err:
        guests.call(t, op_for(t), "chatgpt", "s", "p", 500, "nexus-review", runner=not_signed_in)
    assert not err.value.charged and not err.value.lost and "before sending" in str(err.value)
    assert not any(e.get("kind") == "call" for e in ledger.read_all())


def test_codex_success_without_a_usage_event_is_flagged_unknown_usage():
    guests.enable("chatgpt", "codex")
    t = thrift(demo=False)
    text, entry = guests.call(t, op_for(t), "chatgpt", "s", "p", 500, "nexus-review",
                              runner=fake_runner(codex_out("ok", usage=False)))
    assert text == "ok" and entry["usage_unknown"] is True
    report = ledger.build_report(t.prices, t.config["budget"], days=1)
    assert "1 with unknown usage" in report


def test_codex_that_cannot_start_sends_nothing():
    guests.enable("chatgpt", "codex")
    t = thrift(demo=False)

    def missing(cmd, **kw):
        raise FileNotFoundError("codex")
    with pytest.raises(guests.GuestError) as err:
        guests.call(t, op_for(t), "chatgpt", "s", "p", 500, "nexus-review", runner=missing)
    assert not err.value.charged and not any(e.get("kind") == "call" for e in ledger.read_all())


def test_a_codex_failure_in_a_run_pauses_instead_of_moving_on():
    guests.enable("chatgpt", "codex")
    t = thrift()
    r = nexus.Run(t, "Write a Python function that adds two numbers", "review", limits={"max_rounds": 1},
                  with_guests=["chatgpt"], say=lambda m: None)
    t.demo = False  # the guest call goes through the (failing) Codex runner; Claude stays on the demo client

    def failing(t_, op, name, system, prompt, max_tokens, role, timeout=None):
        raise guests.GuestError("no answer or usage", charged=True, lost=True)
    import thrift_router.guests as g
    old, g.call = g.call, failing
    try:
        w = r.start()
    finally:
        g.call = old
    assert w["status"] == "paused" and "retry-unknown" in w["stop_reason"]
    review = next(x for x in w["tasks"] if x["id"].startswith("review-review"))
    assert review["model"] == "chatgpt" and review["status"] == "outcome_unknown"


def test_parse_codex_ignores_noise_and_untrustworthy_counts():
    seen = guests.parse_codex("warning line\n" + codex_out("hello") + "\nnot json {\n[1, 2]")
    assert seen["text"] == "hello" and seen["usage"]["output_tokens"] == 30 and seen["dispatched"]
    bad = json.dumps({"type": "turn.completed", "usage": {"input_tokens": -1, "output_tokens": "5"}})
    assert guests.parse_codex(bad)["usage"] is None


# ---------------------------------------------------------------- OpenAI API (paid, reserved first)

class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def api_on(monkeypatch):
    guests.enable("chatgpt", "api", model="test-model", price_in=1.0, price_out=4.0)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")


def test_api_reserves_before_sending_and_settles_the_real_cost(monkeypatch):
    api_on(monkeypatch)
    t = thrift(demo=False)
    sent = []

    def opener(req, timeout):
        sent.append(req)
        assert any(e.get("kind") == "reserve" for e in ledger.read_all())  # reserved before it was sent
        return Resp(json.dumps({"model": "test-model", "choices": [{"message": {"content": "ok"}}],
                                "usage": {"prompt_tokens": 1000, "completion_tokens": 100}}).encode())
    text, entry = guests.call(t, op_for(t), "chatgpt", "s", "p", 200, "nexus-review", opener=opener)
    assert text == "ok" and entry["cost_usd"] == pytest.approx(1000 / 1e6 * 1.0 + 100 / 1e6 * 4.0)
    assert sent[0].get_header("Authorization") == "Bearer test-key"
    settle = [e for e in ledger.read_all() if e.get("kind") == "settle"]
    assert settle[-1]["status"] == "settled"


def test_api_without_prices_refuses_before_sending(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    guests._save("chatgpt", {"enabled": True, "backend": "api", "privacy_accepted_at": "now"})
    t = thrift(demo=False)
    with pytest.raises(CannotEnforceBudget):
        guests.call(t, op_for(t), "chatgpt", "s", "p", 200, "nexus-review", opener=lambda *a, **k: 1 / 0)


def test_api_refusal_releases_and_lost_answer_keeps_the_reservation(monkeypatch):
    api_on(monkeypatch)
    t = thrift(demo=False)

    def refused(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 400, "bad", {}, None)
    with pytest.raises(guests.GuestError) as err:
        guests.call(t, op_for(t), "chatgpt", "s", "p", 200, "nexus-review", opener=refused)
    assert not err.value.charged
    assert [e for e in ledger.read_all() if e.get("kind") == "settle"][-1]["status"] == "released"

    def lost(req, timeout):
        raise TimeoutError("slow")
    with pytest.raises(guests.GuestError) as err:
        guests.call(t, op_for(t), "chatgpt", "s", "p", 200, "nexus-review", opener=lost)
    assert err.value.lost
    assert [e for e in ledger.read_all() if e.get("kind") == "settle"][-1]["status"] == "unknown"


def test_api_without_a_key_sends_nothing(monkeypatch):
    api_on(monkeypatch)
    monkeypatch.delenv("OPENAI_API_KEY")
    t = thrift(demo=False)
    with pytest.raises(guests.GuestError, match="OPENAI_API_KEY"):
        guests.call(t, op_for(t), "chatgpt", "s", "p", 200, "nexus-review", opener=lambda *a, **k: 1 / 0)
    assert not any(e.get("kind") == "reserve" for e in ledger.read_all())


# ---------------------------------------------------------------- inside Nexus

def test_review_uses_the_outside_model_as_reviewer_and_claude_builds():
    guests.enable("chatgpt", "codex")
    t = thrift()
    w = nexus.run(t, "Write a Python function that adds two numbers", "review", say=lambda m: None,
                  limits={"max_rounds": 1}, with_guests=["chatgpt"])
    tasks = {x["id"]: x["model"] for x in w["tasks"]}
    assert tasks["build"] != "chatgpt" and tasks["review-review-1"] == "chatgpt"
    assert any(d["choice"] == "outside review" for d in w["decisions"])


def test_consensus_adds_the_outside_answer_within_the_model_limit():
    guests.enable("chatgpt", "codex")
    t = thrift()
    w = nexus.run(t, "Say hi", "consensus", say=lambda m: None, limits={"max_models": 3}, with_guests=["chatgpt"])
    models = [x["model"] for x in w["tasks"]]
    assert "chatgpt" in models and len(models) == 3


def test_a_guest_turned_off_before_resume_moves_to_claude_without_using_anything():
    guests.enable("chatgpt", "codex")
    t = thrift()
    r = nexus.Run(t, "Write a Python function that adds two numbers", "review", limits={"max_rounds": 1},
                  with_guests=["chatgpt"], say=lambda m: None)
    guests.disable("chatgpt")
    r.t = thrift()  # the new settings
    w = r.start()
    review = next(x for x in w["tasks"] if x["id"].startswith("review-review"))
    assert review["model"] != "chatgpt" and review["failures"][0]["model"] == "chatgpt"


def test_report_shows_outside_models_on_their_own():
    guests.enable("chatgpt", "codex")
    t = thrift(demo=False)
    guests.call(t, op_for(t), "chatgpt", "s", "p", 500, "nexus-review", runner=fake_runner(codex_out("ok")))
    text = ledger.build_report(t.prices, t.config["budget"], days=1)
    assert "OUTSIDE MODELS" in text and "ChatGPT through Codex" in text


def test_api_answer_without_usage_is_never_recorded_as_free(monkeypatch):
    """Review H03: a missing usage block must not settle the call at $0."""
    api_on(monkeypatch)
    t = thrift(demo=False)

    def opener(req, timeout):
        return Resp(json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode())
    text, entry = guests.call(t, op_for(t), "chatgpt", "s", "p", 200, "nexus-review", opener=opener)
    assert text == "ok" and entry["cost_usd"] is None
    settle = [e for e in ledger.read_all() if e.get("kind") == "settle"][-1]
    assert settle["status"] == "unknown"
    assert t.budget.ledger.spend_summary()["today"] >= entry["reserved_usd"] > 0  # still counted


def test_consensus_with_two_models_allowed_includes_chatgpt():
    """Review M01: with --max-models 2, one Claude model and ChatGPT still compare answers."""
    guests.enable("chatgpt", "codex")
    t = thrift()
    w = nexus.run(t, "Say hi", "consensus", say=lambda m: None, limits={"max_models": 2}, with_guests=["chatgpt"])
    models = [x["model"] for x in w["tasks"]]
    assert len(models) == 2 and "chatgpt" in models
    assert not any(d["choice"] == "no consensus" for d in w["decisions"])


# ---------------------------------------------------------------- review H03 (0.27.2): every provider answer

def api_answer(payload, raw=None):
    def opener(req, timeout):
        return Resp(raw if raw is not None else json.dumps(payload).encode())
    return opener


def settles():
    return [e for e in ledger.read_all() if e.get("kind") == "settle"]


CONTENT = {"choices": [{"message": {"content": "ok"}}]}


@pytest.mark.parametrize("usage", [
    {},                                                        # empty usage object
    {"prompt_tokens": 10},                                     # a missing count
    {"prompt_tokens": "10", "completion_tokens": 5},           # malformed (text)
    {"prompt_tokens": 10.5, "completion_tokens": 5},           # malformed (not whole)
    {"prompt_tokens": True, "completion_tokens": 5},           # malformed (bool)
    {"prompt_tokens": -10, "completion_tokens": 5},            # negative
    {"prompt_tokens": 10, "completion_tokens": 5, "prompt_tokens_details": {"cached_tokens": 99}},  # impossible
    "lots",                                                    # not an object
])
def test_untrustworthy_usage_is_never_settled_at_zero(monkeypatch, usage):
    api_on(monkeypatch)
    t = thrift(demo=False)
    text, entry = guests.call(t, op_for(t), "chatgpt", "s", "p", 200, "nexus-review",
                              opener=api_answer({**CONTENT, "usage": usage}))
    assert text == "ok" and entry["cost_usd"] is None and entry["outcome"] == "no_usage"
    assert settles()[-1]["status"] == "unknown" and settles()[-1]["actual_usd"] is None
    assert t.budget.ledger.spend_summary()["today"] >= entry["reserved_usd"] > 0


@pytest.mark.parametrize("raw", [b"not json", b"\xff\xfe", b"[1, 2, 3]", b'"text"', b"null"])
def test_invalid_or_non_object_answers_are_unknown_and_pause(monkeypatch, raw):
    api_on(monkeypatch)
    t = thrift(demo=False)
    with pytest.raises(guests.GuestError) as err:
        guests.call(t, op_for(t), "chatgpt", "s", "p", 200, "nexus-review", opener=api_answer(None, raw=raw))
    assert err.value.lost and err.value.charged  # never retried automatically
    assert settles()[-1]["status"] == "unknown"
    assert [e for e in ledger.read_all() if e.get("kind") == "call"][-1]["outcome"] == "invalid_response"


@pytest.mark.parametrize("code,refused", [(400, True), (401, True), (429, True), (408, False), (500, False),
                                          (502, False), (503, False)])
def test_http_errors_are_refused_only_when_openai_did_not_process_them(monkeypatch, code, refused):
    api_on(monkeypatch)
    t = thrift(demo=False)

    def opener(req, timeout):
        raise urllib.error.HTTPError(req.full_url, code, "error", {}, None)
    with pytest.raises(guests.GuestError) as err:
        guests.call(t, op_for(t), "chatgpt", "s", "p", 200, "nexus-review", opener=opener)
    assert settles()[-1]["status"] == ("released" if refused else "unknown")
    assert err.value.lost is (not refused) and err.value.charged is (not refused)


def test_real_cost_above_the_reservation_is_recorded_in_full(monkeypatch):
    api_on(monkeypatch)
    t = thrift(demo=False)
    usage = {"prompt_tokens": 50000, "completion_tokens": 9000}  # far more than the estimate allowed for
    text, entry = guests.call(t, op_for(t), "chatgpt", "s", "p", 10, "nexus-review",
                              opener=api_answer({**CONTENT, "usage": usage}))
    expected = 50000 / 1e6 * 1.0 + 9000 / 1e6 * 4.0
    assert entry["cost_usd"] == pytest.approx(expected) and entry["over_reservation"]
    assert settles()[-1] == {**settles()[-1], "status": "settled", "actual_usd": pytest.approx(expected)}
    assert t.budget.ledger.spend_summary()["today"] == pytest.approx(expected)


@pytest.mark.parametrize("prices", [{"input": float("inf"), "output": 1}, {"input": float("nan"), "output": 1},
                                    {"input": -1, "output": 1}, {"input": "1", "output": 1}, {"input": True, "output": 1},
                                    "cheap"])
def test_invalid_configured_prices_refuse_before_anything_is_sent(monkeypatch, prices):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    guests._save("chatgpt", {"enabled": True, "backend": "api", "model": "m", "privacy_accepted_at": "now",
                             "prices_usd_per_million": prices})
    t = thrift(demo=False)
    with pytest.raises(CannotEnforceBudget):
        guests.call(t, op_for(t), "chatgpt", "s", "p", 200, "nexus-review", opener=lambda *a, **k: 1 / 0)
    assert not any(e.get("kind") == "reserve" for e in ledger.read_all())


@pytest.mark.parametrize("bad", [float("inf"), float("nan"), -0.5])
def test_enabling_refuses_prices_that_are_not_finite_and_non_negative(bad):
    with pytest.raises(ValueError, match="finite"):
        guests.enable("chatgpt", "api", model="m", price_in=bad, price_out=1.0)


def test_an_unknown_openai_outcome_in_a_run_pauses_and_needs_consent_to_resend(monkeypatch):
    api_on(monkeypatch)
    t = thrift()
    r = nexus.Run(t, "Write a Python function that adds two numbers", "review", limits={"max_rounds": 1},
                  with_guests=["chatgpt"], say=lambda m: None)
    t.demo = False
    import thrift_router.guests as g
    real_api = g._call_api
    monkeypatch.setattr(g, "_call_api", lambda *a, **k: real_api(*a[:-1], opener=api_answer(None, raw=b"oops")))
    w = r.start()
    assert w["status"] == "paused" and "retry-unknown" in w["stop_reason"]
    review = next(x for x in w["tasks"] if x["id"].startswith("review-review"))
    assert review["status"] == "outcome_unknown"
    assert sum(1 for e in ledger.read_all() if e.get("provider") == "openai" and e.get("kind") == "call") == 1


# ---------------------------------------------------------------- review M01 (0.27.2): the model limit

def test_a_limit_too_small_for_the_requested_outside_model_is_refused_clearly():
    guests.enable("chatgpt", "codex")
    with pytest.raises(ValueError, match="--max-models 2 or more"):
        nexus.Run(thrift(), "Say hi", "consensus", limits={"max_models": 1}, with_guests=["chatgpt"])


@pytest.mark.parametrize("limit,claude", [(2, 1), (3, 2)])
def test_consensus_fills_the_limit_with_claude_plus_chatgpt_and_never_exceeds_it(limit, claude):
    guests.enable("chatgpt", "codex")
    w = nexus.run(thrift(), "Say hi", "consensus", say=lambda m: None, limits={"max_models": limit},
                  with_guests=["chatgpt"])
    models = [x["model"] for x in w["tasks"]]
    assert models.count("chatgpt") == 1 and len(models) - 1 == claude
    assert len(w["models_attempted"]) <= limit


def test_consensus_with_chatgpt_off_is_refused_before_anything_is_sent():
    with pytest.raises(ValueError, match="ChatGPT is off"):
        nexus.Run(thrift(), "Say hi", "consensus", limits={"max_models": 2}, with_guests=["chatgpt"])
    assert not ledger.read_all()


def test_chatgpt_failing_during_consensus_pauses_without_paying_again(monkeypatch):
    guests.enable("chatgpt", "codex")
    import thrift_router.guests as g

    def lost(*a, **k):
        raise g.GuestError("the answer was lost", charged=True, lost=True)
    monkeypatch.setattr(g, "call", lost)
    w = nexus.run(thrift(), "Say hi", "consensus", say=lambda m: None, limits={"max_models": 2},
                  with_guests=["chatgpt"])
    assert w["status"] == "paused"
    assert next(x for x in w["tasks"] if x["model"] == "chatgpt")["status"] == "outcome_unknown"


def test_an_unexpected_error_from_an_outside_model_is_never_taken_as_a_refusal(monkeypatch):
    guests.enable("chatgpt", "codex")
    import thrift_router.guests as g
    monkeypatch.setattr(g, "call", lambda *a, **k: {}["boom"])
    w = nexus.run(thrift(), "Write a Python function that adds two numbers", "review", say=lambda m: None,
                  limits={"max_rounds": 1}, with_guests=["chatgpt"])
    assert w["status"] == "paused" and "retry-unknown" in w["stop_reason"]
    review = next(x for x in w["tasks"] if x["id"].startswith("review-review"))
    assert review["status"] == "outcome_unknown" and review["model"] == "chatgpt"


# ---------------------------------------------------------------- review 6 (0.27.2): more malformed answers

@pytest.mark.parametrize("raw", [
    b'{"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": NaN, "completion_tokens": 5}}',
    b'{"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": Infinity, "completion_tokens": 5}}',
    b'{"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": [10], "completion_tokens": 5}}',
    b'{"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": {"n": 10}, "completion_tokens": 5}}',
    b'{"choices": [{"message": {"content": "ok"}}], "usage": [10, 5]}',
])
def test_nan_infinite_and_nested_counts_are_unknown_never_zero(monkeypatch, raw):
    api_on(monkeypatch)
    t = thrift(demo=False)
    text, entry = guests.call(t, op_for(t), "chatgpt", "s", "p", 200, "nexus-review", opener=api_answer(None, raw=raw))
    assert text == "ok" and entry["cost_usd"] is None
    assert settles()[-1]["status"] == "unknown"


def test_timeout_after_dispatch_is_unknown(monkeypatch):
    import socket
    api_on(monkeypatch)
    t = thrift(demo=False)

    def slow(req, timeout):
        raise socket.timeout("timed out")
    with pytest.raises(guests.GuestError) as err:
        guests.call(t, op_for(t), "chatgpt", "s", "p", 200, "nexus-review", opener=slow)
    assert err.value.lost and settles()[-1]["status"] == "unknown"


def test_the_provider_request_id_is_kept_for_reconciliation(monkeypatch):
    api_on(monkeypatch)
    t = thrift(demo=False)
    text, entry = guests.call(t, op_for(t), "chatgpt", "s", "p", 200, "nexus-review",
                              opener=api_answer({**CONTENT, "id": "chatcmpl-123",
                                                 "usage": {"prompt_tokens": 10, "completion_tokens": 2}}))
    assert entry["provider_request_id"] == "chatcmpl-123"
    text, entry = guests.call(t, op_for(t), "chatgpt", "s", "p", 200, "nexus-review",
                              opener=api_answer({**CONTENT, "id": "chatcmpl-456"}))
    assert entry["provider_request_id"] == "chatcmpl-456" and entry["cost_usd"] is None


def test_codex_success_with_partial_usage_keeps_the_good_counts_and_flags_the_rest():
    guests.enable("chatgpt", "codex")
    t = thrift(demo=False)
    stream = "\n".join([json.dumps({"type": "turn.started"}),
                        json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}}),
                        json.dumps({"type": "turn.completed", "usage": {"input_tokens": 40, "output_tokens": "x"}})])
    text, entry = guests.call(t, op_for(t), "chatgpt", "s", "p", 500, "nexus-review", runner=fake_runner(stream))
    assert text == "ok" and entry["input_tokens"] == 40 and "output_tokens" not in entry
    assert entry["usage_unknown"] is True and entry["usage_partial"] is True


@pytest.mark.parametrize("usage", [{"input_tokens": -1, "output_tokens": 5}, {"input_tokens": True, "output_tokens": 5},
                                   {"input_tokens": 1.5, "output_tokens": 5}, "lots", [1, 2]])
def test_codex_success_with_malformed_usage_is_unknown_usage(usage):
    guests.enable("chatgpt", "codex")
    t = thrift(demo=False)
    stream = "\n".join([json.dumps({"type": "turn.started"}),
                        json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}}),
                        json.dumps({"type": "turn.completed", "usage": usage})])
    text, entry = guests.call(t, op_for(t), "chatgpt", "s", "p", 500, "nexus-review", runner=fake_runner(stream))
    assert text == "ok" and entry["usage_unknown"] is True


def test_dashboard_spending_shows_unknown_subscription_usage(tmp_path):
    import threading
    import urllib.request
    from http.server import ThreadingHTTPServer
    from thrift_router.web import make_handler
    from conftest import UsageOnlyClient
    t = Thrift(client=UsageOnlyClient(None), demo=True, backend="claude-code")
    t.backend = "claude-code"
    t.ask("What is 2 + 2?", try_once=True, model="haiku")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), None)
    port = httpd.server_address[1]
    httpd.RequestHandlerClass = make_handler(t, port, tmp_path)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/spending", headers={"X-Thrift": "1"})
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.loads(r.read())
        assert data["subscription"]["unknown_runs"] == 1
    finally:
        httpd.shutdown()


def test_guest_with_unmeasured_codex_usage_keeps_its_token_hold():
    from thrift_router import BudgetExceeded

    guests.enable("chatgpt", "codex")
    t = thrift(demo=False)
    t.config.update(codex_overhead_tokens=100, codex_max_tokens_per_day=605)
    seen = []
    runner = fake_runner(codex_out("ok", usage=False), seen=seen)
    _, call = guests.call(t, op_for(t), "chatgpt", "s", "p", 500, "nexus-review", runner=runner)
    assert call["usage_unknown"] and t.subscription_tokens_today("codex") == 602
    with pytest.raises(BudgetExceeded):
        guests.call(t, op_for(t), "chatgpt", "s", "p", 500, "nexus-review", runner=runner)
    assert len(seen) == 1 and len(ledger.held_reservations()) == 0


def test_codex_guest_rejects_stored_api_login_before_dispatch(monkeypatch):
    from test_openai_review import fake_codex

    guests.enable("chatgpt", "codex")
    t = thrift(demo=False)
    seen = []
    fake_codex(monkeypatch, seen=seen, login="Logged in using an API key")
    with pytest.raises(guests.GuestError, match="ChatGPT sign-in"):
        guests.call(t, op_for(t), "chatgpt", "s", "p", 10, "review")
    assert all(x["cmd"][1] != "exec" for x in seen)
    assert not any(e["kind"] in ("token_reserve", "call") for e in ledger.read_all())
