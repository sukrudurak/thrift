"""Fix 1: an unknown batch submission keeps its reservation."""

import pytest

from conftest import entries
from thrift_router import BatchSubmissionUnknown, BudgetExceeded, Thrift, ledger
from thrift_router.demo_client import DemoClient

LIMIT = {"budget": {"strict": True, "daily_usd": 0.15, "monthly_usd": 50}}
ITEMS = ["What is DNS?", "What is TCP?", "What is UDP?"]  # ~$0.12 upper bound at the Sonnet batch price


class AcceptedThenTimeoutClient(DemoClient):
    """The provider accepts the batch, then the connection times out before the id arrives."""

    def __init__(self):
        super().__init__()
        self.accepted = 0
        real_create = self.messages.batches.create

        def create(requests):
            real_create(requests=requests)
            self.accepted += 1
            raise TimeoutError("read timed out")

        self.messages.batches.create = create


class RejectingClient(DemoClient):
    def __init__(self):
        super().__init__()
        self.attempts = 0

        def create(requests):
            self.attempts += 1
            err = RuntimeError("invalid request: bad model")
            err.status_code = 400
            raise err

        self.messages.batches.create = create


def test_unknown_outcome_keeps_the_reservation_across_a_restart(data_dir):
    client = AcceptedThenTimeoutClient()
    t = Thrift(client=client, config=LIMIT)
    with pytest.raises(BatchSubmissionUnknown) as err:
        t.batch_submit(ITEMS, mode="write")
    assert client.accepted == 1, "submitted exactly once: no retry"
    assert client.options.get("max_retries") == 0, "the SDK's automatic retries are off for batch creation"
    ref = str(err.value).split("Local reference: ")[1].split(".")[0]
    assert ref.startswith("batchref_")

    held = ledger.held_reservations()
    assert len(held) == 1 and held[0]["status"] == "batch submission outcome unknown" and ref in held[0]["detail"]
    assert not [c for c in entries("call") if c.get("cost_usd")], "nothing is shown as confirmed spending"
    report = t.report()
    assert "BUDGET HELD" in report and ref in report and "not confirmed spending" in report

    with pytest.raises(BudgetExceeded):
        t.ask("Write a haiku", mode="write")

    fresh = Thrift(client=DemoClient(), config=LIMIT)  # a new process / restart, same data folder
    with pytest.raises(BudgetExceeded):
        fresh.ask("Write a haiku", mode="write")

    fresh.batch_resolve(ref, not_accepted=True)
    assert ledger.held_reservations() == []
    fresh.ask("Write a haiku", mode="write")  # the allowance is available again


def test_resolving_with_the_real_batch_id_lets_it_be_collected_once(tmp_path):
    client = AcceptedThenTimeoutClient()
    t = Thrift(client=client, config={"budget": {"daily_usd": 5, "monthly_usd": 50}})
    with pytest.raises(BatchSubmissionUnknown) as err:
        t.batch_submit(ITEMS, mode="write")
    ref = str(err.value).split("Local reference: ")[1].split(".")[0]
    from thrift_router import paths
    batch_id = next(p.stem for p in (paths.data_dir() / "demo_batches").glob("*.json"))  # as seen in the Console
    t.batch_resolve(ref, batch_id=batch_id)
    rows = t.batch_collect(batch_id, tmp_path / "out")
    again = t.batch_collect(batch_id, tmp_path / "out")
    assert len(rows) == 3 and not any(r["newly_recorded"] for r in again)
    assert ledger.held_reservations() == [], "the hold is released once every item carries its own cost"
    calls = [c for c in entries("call") if c.get("batch_id") == batch_id]
    assert abs(ledger.spend_summary()["today"] - sum(c["cost_usd"] for c in calls)) < 1e-9


def test_definite_rejection_releases_the_reservation():
    client = RejectingClient()
    t = Thrift(client=client, config=LIMIT)
    with pytest.raises(RuntimeError):
        t.batch_submit(ITEMS, mode="write")
    assert client.attempts == 1
    assert ledger.held_reservations() == [] and ledger.spend_summary()["today"] == 0
    outcome = [e for e in entries("batch_submission")][-1]
    assert outcome["outcome"] == "rejected"
    t.ask("Write a haiku", mode="write")  # nothing is held


def test_server_error_is_treated_as_uncertain():
    client = DemoClient()

    def create(requests):
        err = RuntimeError("internal server error")
        err.status_code = 500
        raise err

    client.messages.batches.create = create
    t = Thrift(client=client, config=LIMIT)
    with pytest.raises(BatchSubmissionUnknown):
        t.batch_submit(ITEMS, mode="write")
    assert ledger.held_reservations()[0]["status"] == "batch submission outcome unknown"


@pytest.mark.parametrize("usage", [None, {}, {"input_tokens": 10}, {"input_tokens": True, "output_tokens": 2}])
def test_batch_accounting_requires_complete_trusted_usage(tmp_path, usage):
    client = DemoClient()
    t = Thrift(client=client)
    batch = t.batch_submit(["one", "two"])
    results = list(client.messages.batches.results(batch))
    results[-1].result.message.usage = usage
    client.messages.batches.results = lambda _: iter(results)
    hold = entries("reserve")[0]["amount_usd"]
    with pytest.raises(ValueError, match="usable usage"):
        t.batch_collect(batch, tmp_path)
    assert not entries("call") and not entries("settle")
    assert ledger.spend_summary()["today"] == hold > 0


def test_demo_batch_cannot_be_collected_into_live_ledger(tmp_path):
    demo = Thrift(demo=True)
    batch = demo.batch_submit(["offline fixture"])
    live = Thrift(client=DemoClient())
    with pytest.raises(ValueError, match="ledger"):
        live.batch_collect(batch, tmp_path)
    assert not ledger.Books(ledger.LIVE_LEDGER).read_all()
    demo.batch_collect(batch, tmp_path)
    assert not demo.budget.ledger.held_reservations()


def test_interrupted_batch_can_be_attached_after_restart_without_resubmission(tmp_path, data_dir):
    class Interrupted(BaseException):
        pass

    client = DemoClient()
    create = client.messages.batches.create
    accepted = []

    def interrupted(requests):
        accepted.append(create(requests).id)
        raise Interrupted()

    client.messages.batches.create = interrupted
    with pytest.raises(Interrupted):
        Thrift(client=client).batch_submit(["offline fixture"])
    ref = next((data_dir / "batches").glob("batchref_*.json")).stem
    fresh = Thrift(client=client)
    assert len(accepted) == 1 and ledger.spend_summary()["today"] > 0
    fresh.batch_resolve(ref, batch_id=accepted[0])
    fresh.batch_collect(accepted[0], tmp_path)
    fresh.batch_collect(accepted[0], tmp_path)
    assert len(accepted) == len(entries("call")) == len(entries("settle")) == 1
    assert ledger.spend_summary()["today"] == entries("call")[0]["cost_usd"]
