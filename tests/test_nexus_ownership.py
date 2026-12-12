"""Review H02 (0.27.2): an existing Nexus workspace is only written by the process that owns its lock.

A dashboard or command-line resume may hold a copy loaded earlier. That copy must never be saved over newer
work, completed paid tasks must never be repeated, and retry consent travels in memory until the lock is held.
Simulated providers only.
"""

import pytest

from thrift_router import Thrift, nexus
from thrift_router.demo_client import DemoClient

from conftest import CountingClient, LostResponseClient

GOAL = "Write a Python function that adds two numbers"


class PausingClient(CountingClient):
    """Asks the run to pause during its first call, like a user pressing Pause in another window."""

    def __init__(self, run_id_box):
        super().__init__()
        create = self.messages.create

        def pausing(**kw):
            if self.creates == 0 and run_id_box:
                nexus.control(run_id_box[0], "pause")
            return create(**kw)
        self.messages.create = pausing


def paid_calls(w):
    return sum(1 for x in w["tasks"] if x.get("status") in ("done", "failed_charged", "outcome_unknown"))


def test_a_stale_copy_cannot_undo_work_finished_by_another_owner():
    t = Thrift(client=CountingClient())
    r = nexus.Run(t, GOAL, "review", limits={"max_rounds": 1}, check_names=["has_code"], say=lambda m: None)
    r.w["status"] = "paused"
    r.save()
    rid = r.w["run_id"]
    stale = nexus.load(rid)  # the dashboard loads it ...
    stale["retry_unknown"] = True

    other = Thrift(client=CountingClient())  # ... meanwhile the command line finishes the run
    done = nexus.Run(other, GOAL, workspace=nexus.load(rid), say=lambda m: None).start()
    assert done["status"] == "done"
    finished = nexus.load(rid)

    late = Thrift(client=CountingClient())  # ... then the dashboard's resume finally starts
    w = nexus.Run(late, stale["goal"], workspace=stale, say=lambda m: None).start()
    assert late.client.creates == 0  # nothing was repeated
    after = nexus.load(rid)
    assert after["tasks"] == finished["tasks"] and after["op_ids"] == finished["op_ids"]
    assert after["spent_usd"] == finished["spent_usd"] and w["status"] == "done"


def test_resume_continues_from_the_newest_workspace_without_repeating_paid_tasks():
    box = []
    first = Thrift(client=PausingClient(box))
    r = nexus.Run(first, GOAL, "review", limits={"max_rounds": 1}, check_names=["has_code"], say=lambda m: None)
    box.append(r.w["run_id"])
    r.save()
    stale = nexus.load(r.w["run_id"])  # an independent copy, loaded before any work
    w1 = r.start()
    assert w1["status"] == "paused" and first.client.creates == 1  # the build was paid for, then it paused
    build = next(x for x in w1["tasks"] if x["id"] == "build")

    second = Thrift(client=CountingClient())
    w2 = nexus.Run(second, stale["goal"], workspace=stale, say=lambda m: None).start()
    assert w2["status"] == "done"
    assert next(x for x in w2["tasks"] if x["id"] == "build") == build  # the paid build was kept, not redone
    assert second.client.creates == len(w2["tasks"]) - 1  # only the review was sent
    assert set(w1["op_ids"]) <= set(w2["op_ids"])


def test_resume_of_a_run_owned_elsewhere_changes_nothing():
    t = Thrift(client=CountingClient())
    r = nexus.Run(t, GOAL, "solo", say=lambda m: None)
    r.w["status"] = "paused"
    r.save()
    rid = r.w["run_id"]
    before = (nexus.folder() / rid / "workspace.json").read_bytes()
    holder = nexus.acquire(rid)
    try:
        with pytest.raises(nexus.Busy):
            nexus.resume(t, rid, retry_unknown=True, say=lambda m: None)
    finally:
        nexus.release(rid, holder)
    assert (nexus.folder() / rid / "workspace.json").read_bytes() == before and t.client.creates == 0


@pytest.mark.parametrize("consent", [False, True])
def test_retry_consent_travels_in_memory_and_is_needed_to_resend(consent):
    lost = Thrift(client=LostResponseClient())
    w = nexus.run(lost, GOAL, "solo", check_names=["has_code"], say=lambda m: None)
    assert w["status"] == "paused" and w["tasks"][0]["status"] == "outcome_unknown"
    assert "retry_unknown" not in nexus.load(w["run_id"]) or not nexus.load(w["run_id"])["retry_unknown"]

    again = Thrift(client=CountingClient())
    w2 = nexus.resume(again, w["run_id"], retry_unknown=consent, say=lambda m: None)
    assert again.client.creates == (1 if consent else 0)
    assert w2["status"] == ("done" if consent else "paused")


def test_a_workspace_from_before_stage_b_still_resumes():
    """Backwards compatibility: 0.26 workspaces have no "guests" key and old ledgers have no ledger choice."""
    t = Thrift(client=CountingClient())
    r = nexus.Run(t, GOAL, "solo", check_names=["has_code"], say=lambda m: None)
    r.w["status"] = "paused"
    old = {k: v for k, v in r.w.items() if k != "guests"}
    (nexus.folder() / r.w["run_id"]).mkdir(parents=True, exist_ok=True)
    (nexus.folder() / r.w["run_id"] / "workspace.json").write_text(__import__("json").dumps(old), encoding="utf-8")
    w = nexus.resume(t, r.w["run_id"], say=lambda m: None)
    assert w["status"] == "done" and w["guests"] == []
