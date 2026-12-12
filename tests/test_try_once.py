"""Try once: one attempt makes at most one outbound request, SDK retries included."""

import pytest

from thrift_router import Thrift
from thrift_router.demo_client import DemoClient

from conftest import entries


class RecordingClient(DemoClient):
    """Records every outbound request: model calls and token counts."""

    def __init__(self, fail_effort=False):
        super().__init__()
        self.requests = []
        create, count = self.messages.create, self.messages.count_tokens

        def recording_create(**kwargs):
            self.requests.append(("create", kwargs["model"], kwargs))
            if fail_effort:
                err = RuntimeError("effort is not supported for this model")
                err.status_code = 400
                raise err
            return create(**kwargs)

        def recording_count(**kwargs):
            self.requests.append(("count_tokens", kwargs["model"], kwargs))
            return count(**kwargs)

        self.messages.create = recording_create
        self.messages.count_tokens = recording_count


def make(client=None):
    client = client or RecordingClient()
    return Thrift(client=client, demo=True), client


def test_one_attempt_is_one_outbound_request_even_when_a_check_fails():
    thrift, client = make()
    result = thrift.ask("Give me the invoice data", model="sonnet", try_once=True,
                        schema={"type": "object", "required": ["total"]})
    assert [r[0] for r in client.requests] == ["create"]          # no count_tokens, no sorting, no retry
    assert client.options.get("max_retries") == 0                   # SDK automatic retries are off
    assert result.status == "failed"
    assert result.try_once and result.label.startswith("✋ Try once")
    assert result.next_steps and result.next_steps[0]["failed"][0]["check"] == "json_schema"
    assert "finish here (no more requests)" in result.next_steps[0]["choices"]
    assert len(entries("call")) == 1


def test_needs_a_workload_mode_or_model_so_nothing_is_spent_choosing():
    thrift, client = make()
    with pytest.raises(ValueError, match="Try once needs"):
        thrift.ask("hello", try_once=True)
    assert client.requests == []


def test_mode_uses_its_saved_start_step_without_the_receptionist():
    thrift, client = make()
    result = thrift.ask("Write a short note about colour", mode="write", try_once=True)
    assert len(client.requests) == 1
    assert "haiku" not in client.requests[0][1]
    assert result.next_steps == [] or result.status != "verified"


def test_no_second_attempt_without_effort():
    thrift, client = make(RecordingClient(fail_effort=True))
    with pytest.raises(RuntimeError):
        thrift.ask("Explain caching", model="sonnet", try_once=True)
    assert [r[0] for r in client.requests] == ["create"]


def test_normal_mode_still_retries_and_moves_up():
    thrift, client = make()
    thrift.ask("Give me the invoice data", model=None, mode="code",
               schema={"type": "object", "required": ["total"]})
    assert sum(1 for r in client.requests if r[0] == "create") > 1


def test_repair_sends_only_the_failed_part():
    thrift, client = make()
    row = 'Q7,"Which port does HTTPS use?",443,443,80,22'
    result = thrift.repair(row, "question 7 has two duplicate answers", requirements="4 different options")
    assert [r[0] for r in client.requests] == ["create"]
    sent = client.requests[0][2]["messages"][-1]["content"][-1]["text"]
    assert row in sent and "duplicate answers" in sent and "Q6" not in sent
    assert result.try_once


def test_unknown_model_line_is_a_clear_error():
    thrift, client = make()
    with pytest.raises(ValueError, match="No mythos model"):
        thrift.ask("hi", model="mythos", try_once=True)
    assert client.requests == []


def test_no_api_key_gives_a_clear_message_and_sends_nothing(monkeypatch, capsys):
    import pytest
    from thrift_router import cli
    from thrift_router.core import NoApiKey, Thrift
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    with pytest.raises(NoApiKey):
        Thrift()
    for argv in (["hello"], ["agent"], ["nexus", "run", "task"]):
        try:
            code = cli.main(argv)
            said = capsys.readouterr().out
        except SystemExit as stop:
            code, said = 1, str(stop.code)
        assert code == 1 and "No Claude API key was found" in said and "--backend claude-code" in said
        assert "Traceback" not in said
