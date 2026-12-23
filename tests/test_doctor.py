"""thrift-router doctor: plain answers, no model calls, no keys on the screen."""

import json
from types import SimpleNamespace as NS

import pytest

from conftest import CountingClient
from thrift_router import cli, demo_client, doctor, ledger, paths


@pytest.fixture(autouse=True)
def no_provider(monkeypatch):
    for name in ("ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "THRIFT_BACKEND"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("shutil.which", lambda name: None)


def _claude(monkeypatch, status):
    """Pretend Claude Code is installed and answers `claude auth status` like this."""
    monkeypatch.setattr("shutil.which", lambda name: "/bin/claude" if name == "claude" else None)
    monkeypatch.setattr("thrift_router.claude_code.api_key_setting", lambda: None)

    def run(cmd, **kwargs):
        assert cmd == ["/bin/claude", "auth", "status"], "doctor may only ask Claude Code about the sign-in"
        assert "ANTHROPIC_API_KEY" not in kwargs["env"]
        return NS(stdout=status, stderr="", returncode=0)
    monkeypatch.setattr(doctor.subprocess, "run", run)


def _row(result, name):
    return next(c for c in result["checks"] if c["check"] == name)


def _write_settings(text):
    paths.data_dir()
    paths.user_config_file().write_text(text, encoding="utf-8")


def test_a_new_user_gets_one_clear_next_step():
    r = doctor.run()
    assert not r["ready"] and "ANTHROPIC_API_KEY" in r["next"] and "--demo" in r["next"]
    assert "Start here" in doctor.text(r)


def test_a_signed_in_claude_code_user_is_pointed_to_their_plan(monkeypatch):
    _claude(monkeypatch, '{"loggedIn": true}')
    assert "providers --use claude-code" in doctor.run()["next"]
    _write_settings('{"default_backend": "claude-code"}')
    r = doctor.run()
    assert r["ready"] and r["backend"] == "claude-code"
    assert "no money is charged" in _row(r, "Daily limit")["text"]


@pytest.mark.parametrize("said, status, words", [
    ('{"loggedIn": false}', "problem", "claude auth login"),
    ("error: unknown command 'auth'", "warn", "Run `claude` once")])
def test_claude_code_that_is_signed_out_or_too_old_to_say(monkeypatch, said, status, words):
    _claude(monkeypatch, said)
    row = doctor.check_subscription()
    assert row["status"] == status and words in row["fix"]


def test_an_api_key_inside_claude_codes_settings_is_a_problem(monkeypatch):
    _claude(monkeypatch, '{"loggedIn": true}')
    monkeypatch.setattr("thrift_router.claude_code.api_key_setting", lambda: "settings.json")
    assert doctor.check_subscription()["status"] == "problem"


def test_a_working_key_is_ready_and_makes_no_model_call():
    client = CountingClient()
    r = doctor.run(client=client)
    assert r["ready"] and _row(r, "Models and prices")["status"] == "ok"
    assert client.creates == 0 and not ledger.read_all()


def test_a_new_model_without_a_price_is_explained(monkeypatch):
    new = ("claude-sonnet-99", "Claude Sonnet 99", "sonnet", "2099-01-01")
    monkeypatch.setattr(demo_client, "FAKE_MODELS", [new] + demo_client.FAKE_MODELS)
    r = doctor.run(client=demo_client.DemoClient())
    row = _row(r, "Models and prices")
    assert r["ready"] and row["status"] == "warn" and "Claude Sonnet 99 is out" in row["text"]
    monkeypatch.setattr(demo_client, "FAKE_MODELS", [new])  # no older Sonnet to fall back to
    r = doctor.run(client=demo_client.DemoClient())
    assert not r["ready"] and "claude-sonnet-99" in _row(r, "Models and prices")["text"]


@pytest.mark.parametrize("code, status", [(401, "problem"), (None, "warn")])
def test_a_refused_key_and_a_missing_network_are_told_apart(code, status):
    def fail(limit=100):
        err = RuntimeError("secret detail")
        err.status_code = code
        raise err
    r = doctor.run(client=NS(models=NS(list=fail)))
    assert _row(r, "Claude API key")["status"] == status
    assert "secret detail" not in doctor.text(r)


def test_offline_never_builds_a_client_or_prints_the_key(monkeypatch, capsys):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-very-secret")
    monkeypatch.setattr(doctor, "_client", lambda: pytest.fail("offline must not contact Anthropic"))
    assert cli.main(["doctor", "--offline"]) == 0
    out = capsys.readouterr().out
    assert "very-secret" not in out and "wasn't checked" in out


def test_a_broken_settings_file_is_named_and_the_command_still_finishes(capsys):
    _write_settings('{"budget": {')
    assert cli.main(["doctor", "--json"]) == 1
    row = _row(json.loads(capsys.readouterr().out), "Settings")
    assert row["status"] == "problem" and "config.json" in row["text"]


def test_no_limit_and_a_pause_without_readings_are_warnings():
    _write_settings(json.dumps({"budget": {"daily_usd": None, "monthly_usd": None},
                                "allowance": {"keep_weekly_percent": 10}}))
    r = doctor.run(client=CountingClient())
    assert r["ready"]
    assert _row(r, "Budget")["status"] == "warn"
    assert "allowance setup" in _row(r, "Allowance pause")["fix"]
