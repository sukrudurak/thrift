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
    assert entry["input_tokens"] == 120 and entry["cache_read_input_tokens"] == 20 and entry["output_tokens"] == 30


def test_codex_timeout_is_recorded_as_lost_and_never_free():
    guests.enable("chatgpt", "codex")
    t = thrift(demo=False)
    with pytest.raises(guests.GuestError) as err:
        guests.call(t, op_for(t), "chatgpt", "s", "p", 500, "nexus-review", runner=fake_runner(timeout=True))
    assert err.value.lost and err.value.charged
    lost = [e for e in ledger.read_all() if e.get("outcome") == "lost"]
    assert lost and lost[0]["cost_usd"] is None


def test_codex_failure_without_usage_is_not_counted_as_charged():
    guests.enable("chatgpt", "codex")
    t = thrift(demo=False)
    with pytest.raises(guests.GuestError) as err:
        guests.call(t, op_for(t), "chatgpt", "s", "p", 500, "nexus-review", runner=fake_runner("", code=1))
    assert not err.value.charged and not err.value.lost


def test_parse_codex_ignores_noise():
    text, usage = guests.parse_codex("warning line\n" + codex_out("hello") + "\nnot json {")
    assert text == "hello" and usage["output_tokens"] == 30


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
