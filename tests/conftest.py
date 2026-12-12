"""Shared fixtures. Every test uses its own data folder and the demo client: no paid calls."""

import json
import time
from types import SimpleNamespace as NS

import pytest

from thrift_router import ledger, paths
from thrift_router.demo_client import DemoClient


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    folder = tmp_path / "thrift-home"
    folder.mkdir()
    monkeypatch.setenv("THRIFT_HOME", str(folder))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    paths.set_data_dir(folder)
    ledger.LEDGER_NAME = "ledger.jsonl"
    yield folder
    ledger.LEDGER_NAME = "ledger.jsonl"


def entries(kind=None):
    rows = ledger.read_all()
    return [e for e in rows if kind is None or e.get("kind") == kind]


class SlowClient(DemoClient):
    """Demo client whose calls take a while, so two requests really overlap."""

    def __init__(self, delay=0.4):
        super().__init__()
        create = self.messages.create

        def slow_create(**kwargs):
            time.sleep(delay)
            return create(**kwargs)

        self.messages.create = slow_create


class LostResponseClient(DemoClient):
    """The call is sent but the response is lost (like a timeout)."""

    def __init__(self):
        super().__init__()

        def lost(**kwargs):
            raise TimeoutError("read timed out")

        self.messages.create = lost


class ApiErrorClient(DemoClient):
    """The API answers with an error (nothing processed, nothing charged)."""

    def __init__(self):
        super().__init__()

        def error(**kwargs):
            err = RuntimeError("overloaded")
            err.status_code = 529
            raise err

        self.messages.create = error


class CountingClient(DemoClient):
    def __init__(self):
        super().__init__()
        self.creates = 0
        create = self.messages.create

        def counting(**kwargs):
            self.creates += 1
            return create(**kwargs)

        self.messages.create = counting


def write_legacy_ledger(folder, cost=0.01):
    """Lines exactly as v0.2 / v0.3 wrote them (no ids, no reservations, no status)."""
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    lines = [
        {"time": now, "kind": "call", "role": "receptionist", "model_id": "claude-haiku-5-5", "model_name": "Haiku 5.5",
         "line": "haiku", "effort": "low", "step": 0, "task_type": "sorting", "cost_usd": 0.0001,
         "input_tokens": 300, "output_tokens": 30, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0},
        {"time": now, "kind": "call", "role": "answer", "model_id": "claude-sonnet-5-5", "model_name": "Sonnet 5.5",
         "line": "sonnet", "effort": "high", "step": 1, "task_type": "question", "cost_usd": cost,
         "input_tokens": 1000, "output_tokens": 500, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0},
        {"time": now, "kind": "request", "task_type": "question", "mode": None, "start_step": 1, "final_step": 1,
         "final_model": "Sonnet 5.5", "cost_usd": cost + 0.0001},
    ]
    with (folder / "ledger.jsonl").open("a") as f:
        for line in lines:
            f.write(json.dumps(line) + "\n")
    return cost + 0.0001


__all__ = ["entries", "SlowClient", "LostResponseClient", "ApiErrorClient", "CountingClient", "write_legacy_ledger", "NS"]


class UsageOnlyClient(DemoClient):
    """Answers normally, but reports the usage the test gives (None: no usage at all)."""

    def __init__(self, usage):
        super().__init__()
        create = self.messages.create

        def answer(**kw):
            r = create(**kw)
            return NS(content=r.content, usage=usage, model=r.model)
        self.messages.create = answer
