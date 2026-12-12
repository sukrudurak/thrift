"""Review H01 (0.27.2): dashboard jobs share one paid-action lock and each writes to its own ledger.

A live Nexus run and a demo benchmark on the same page used to share one process-wide ledger choice, so the
demo run could move live entries into the demo ledger. Simulated providers only: no paid calls.
"""

import json
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from thrift_router import Thrift, ledger, nexus, paths
from thrift_router.demo_client import DemoClient
from thrift_router.web import make_handler


class GatedClient(DemoClient):
    """A live-looking provider whose calls wait until the test opens the gate."""

    def __init__(self):
        super().__init__()
        self.gate, self.entered, self.calls = threading.Event(), threading.Event(), 0
        create = self.messages.create

        def gated(**kw):
            self.calls += 1
            self.entered.set()
            assert self.gate.wait(20), "the test never opened the gate"
            return create(**kw)
        self.messages.create = gated


class FailingClient(DemoClient):
    def __init__(self):
        super().__init__()

        def boom(**kw):
            raise RuntimeError("provider crashed")
        self.messages.create = boom


def serve(t, tmp_path):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), None)
    port = httpd.server_address[1]
    httpd.RequestHandlerClass = make_handler(t, port, tmp_path)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{port}"


def call(base, path, body=None):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json", "X-Thrift": "1"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read())


def wait_idle(base, rid, seconds=20):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        status, run = call(base, f"/api/nexus/run?id={rid}")
        if not run["running"]:
            return run
        time.sleep(0.05)
    raise AssertionError("the run did not finish")


def rows(name):
    file = paths.data_dir() / name
    return [json.loads(x) for x in file.read_text(encoding="utf-8").splitlines() if x.strip()] if file.exists() else []


GOAL = {"goal": "Write a Python function that adds two numbers", "mode": "solo", "checks": ["has_code"],
        "max_usd": 0.5, "accept_paid": True}


@pytest.fixture()
def live(tmp_path):
    client = GatedClient()
    t = Thrift(client=client)  # not a demo: entries belong in the live ledger
    httpd, base = serve(t, tmp_path)
    yield base, t, client
    client.gate.set()
    httpd.shutdown()


def test_ledger_choice_is_per_thread_and_never_moves_the_default():
    seen = {}

    def demo_job():
        with ledger.using(ledger.DEMO_LEDGER):
            Thrift(demo=True)  # used to switch the whole process to the demo ledger
            ledger.write({"kind": "call", "who": "demo"})
            seen["demo"] = ledger.current_name()
    th = threading.Thread(target=demo_job)
    th.start()
    th.join()
    ledger.write({"kind": "call", "who": "live"})
    assert seen["demo"] == ledger.DEMO_LEDGER and ledger.LEDGER_NAME == ledger.LIVE_LEDGER
    assert [r["who"] for r in rows(ledger.LIVE_LEDGER)] == ["live"]
    assert [r["who"] for r in rows(ledger.DEMO_LEDGER)] == ["demo"]


def test_demo_benchmark_cannot_run_while_a_live_nexus_call_is_in_flight(live):
    base, t, client = live
    status, started = call(base, "/api/nexus/start", GOAL)
    assert status == 200
    assert client.entered.wait(10)  # the live call is in flight
    status, err = call(base, "/api/benchmark", {"example": "invoices", "demo": True})
    assert status == 409 and err["busy"]
    assert ledger.LEDGER_NAME == ledger.LIVE_LEDGER and not rows(ledger.DEMO_LEDGER)
    client.gate.set()
    wait_idle(base, started["id"])
    live_rows = rows(ledger.LIVE_LEDGER)
    assert any(r.get("kind") == "reserve" for r in live_rows) and any(r.get("kind") == "call" for r in live_rows)
    assert not rows(ledger.DEMO_LEDGER)  # nothing live was misplaced


def test_demo_benchmark_after_a_live_run_writes_only_to_the_demo_ledger(live):
    base, t, client = live
    client.gate.set()
    status, started = call(base, "/api/nexus/start", GOAL)
    wait_idle(base, started["id"])
    before = rows(ledger.LIVE_LEDGER)
    status, bench = call(base, "/api/benchmark", {"example": "invoices", "demo": True})
    assert status == 200 and bench["demo"]
    assert rows(ledger.LIVE_LEDGER) == before and rows(ledger.DEMO_LEDGER)
    assert ledger.LEDGER_NAME == ledger.LIVE_LEDGER


def test_only_one_of_two_simultaneous_nexus_starts_is_admitted(live):
    base, t, client = live
    results = []

    def start():
        results.append(call(base, "/api/nexus/start", GOAL)[0])
    threads = [threading.Thread(target=start) for _ in range(4)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert sorted(results) == [200, 409, 409, 409]
    client.gate.set()


def test_the_lock_is_released_after_a_run_fails(tmp_path):
    t = Thrift(client=FailingClient())
    httpd, base = serve(t, tmp_path)
    try:
        for _ in range(2):  # the second start is admitted only if the first released the lock
            status, started = call(base, "/api/nexus/start", GOAL)
            assert status == 200
            run = wait_idle(base, started["id"])
            assert run["status"] != "running"
        status, _ = call(base, "/api/benchmark", {"example": "invoices", "demo": True})
        assert status == 200
    finally:
        httpd.shutdown()


def test_a_rejected_start_releases_the_lock(live):
    base, t, client = live
    status, _ = call(base, "/api/nexus/start", {**GOAL, "mode": "no-such-mode"})
    assert status == 400
    client.gate.set()
    status, _ = call(base, "/api/nexus/start", GOAL)
    assert status == 200


def test_pause_and_stop_work_while_a_run_holds_the_lock(live):
    base, t, client = live
    status, started = call(base, "/api/nexus/start", {**GOAL, "mode": "review"})
    rid = started["id"]
    assert client.entered.wait(10)
    status, _ = call(base, "/api/nexus/pause", {"id": rid})  # must not wait for the lock
    assert status == 200
    client.gate.set()
    run = wait_idle(base, rid)
    assert run["status"] == "paused"
    status, _ = call(base, "/api/nexus/stop", {"id": rid})
    assert status == 200
    status, _ = call(base, "/api/benchmark", {"example": "invoices", "demo": True})
    assert status == 200  # the lock came back after the pause
