"""Cross-provider review (0.27.2): Claude calls get the same rule as outside models.
Missing or malformed usage is unknown, never $0 or zero tokens. Simulated clients only."""

import json
from types import SimpleNamespace as NS

import pytest

from thrift_router import Thrift, ledger
from thrift_router.accounting import trusted_usage
from thrift_router.claude_code import ClaudeCodeError, parse
from thrift_router.demo_client import DemoClient


class UsageClient(DemoClient):
    """Answers normally, but with the usage the test gives."""

    def __init__(self, usage, backend=None):
        super().__init__()
        create = self.messages.create
        if backend:
            self.backend = backend

        def answer(**kw):
            r = create(**kw)
            return NS(content=r.content, usage=usage, model=r.model)
        self.messages.create = answer


def calls():
    return [e for e in ledger.read_all() if e.get("kind") == "call"]


@pytest.mark.parametrize("raw,ok", [
    (NS(input_tokens=10, output_tokens=5, cache_creation_input_tokens=None, cache_read_input_tokens=0), True),
    ({"input_tokens": 10, "output_tokens": 5}, True),
    (None, False), ({}, False), ({"input_tokens": 10}, False), ({"input_tokens": -1, "output_tokens": 5}, False),
    ({"input_tokens": "10", "output_tokens": 5}, False), ({"input_tokens": 1.5, "output_tokens": 5}, False),
    ({"input_tokens": True, "output_tokens": 5}, False),
    ({"input_tokens": 1, "output_tokens": 5, "cache_read_input_tokens": -3}, False),
])
def test_trusted_usage(raw, ok):
    assert (trusted_usage(raw) is not None) is ok


@pytest.mark.parametrize("usage", [None, NS(input_tokens=None, output_tokens=None), NS(input_tokens=-5, output_tokens=2),
                                   NS(input_tokens="9", output_tokens=2)])
def test_claude_api_answer_without_usable_usage_is_unknown_not_free(usage):
    t = Thrift(client=UsageClient(usage))
    r = t.ask("What is 2 + 2?", try_once=True, model="haiku")
    row = calls()[-1]
    assert row["cost_usd"] is None and row["outcome"] == "no_usage" and row["usage_unknown"]
    settle = [e for e in ledger.read_all() if e.get("kind") == "settle"][-1]
    assert settle["status"] == "unknown"
    assert r.answer  # the answer itself is still usable


def test_claude_api_with_good_usage_is_unchanged():
    t = Thrift(client=UsageClient(NS(input_tokens=100, output_tokens=20, cache_creation_input_tokens=0,
                                     cache_read_input_tokens=0)))
    t.ask("What is 2 + 2?", try_once=True, model="haiku")
    assert calls()[-1]["cost_usd"] > 0 and "usage_unknown" not in calls()[-1]


def test_claude_code_output_without_usage_is_passed_on_as_missing():
    out = json.dumps({"type": "result", "result": "4", "total_cost_usd": 0.001})
    assert parse(out, "", 0, "haiku").usage is None
    bad = json.dumps({"type": "result", "result": "x", "is_error": True})
    with pytest.raises(ClaudeCodeError) as err:
        parse(bad, "", 1, "haiku")
    assert err.value.usage is None  # recorded as a lost run, not as an error that used 0 tokens


def test_subscription_run_without_usage_keeps_its_token_hold():
    client = UsageClient(None, backend="claude-code")
    t = Thrift(client=client, demo=True, backend="claude-code")
    t.backend = "claude-code"
    t.ask("What is 2 + 2?", try_once=True, model="haiku")
    row = calls()[-1]
    assert row["usage_unknown"] and row["outcome"] == "no_usage" and row["cost_usd"] == 0.0
    assert t.subscription_tokens_today() > 0  # the hold made before the run still counts against the cap
