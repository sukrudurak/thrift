"""The local dashboard: audit, benchmark, save rule and spending endpoints (demo, no paid calls)."""

import json
import threading
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from thrift_router import Thrift
from thrift_router.web import make_handler


@pytest.fixture()
def server(tmp_path):
    (tmp_path / "app.py").write_text('import anthropic\nc = anthropic.Anthropic()\n'
                                     'def f(x):\n    return c.messages.create(model="claude-opus-5-5", max_tokens=100,'
                                     ' messages=[{"role": "user", "content": x}])\n')
    t = Thrift(demo=True)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), None)
    port = httpd.server_address[1]
    httpd.RequestHandlerClass = make_handler(t, port, tmp_path)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{port}", t
    httpd.shutdown()


def call(base, path, body=None, header=True):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json", **({"X-Thrift": "1"} if header else {})})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read())


def test_dashboard_runs_audit_benchmark_and_saves_a_rule(server):
    base, t = server
    status, audit = call(base, "/api/audit", {})
    assert status == 200 and audit["calls"] == 1 and audit["findings"]
    status, bench = call(base, "/api/benchmark", {"example": "invoices"})
    assert status == 200 and bench["demo"] and bench["evidence"]["shared"] == 8
    assert bench["recommendation"]["strategy"] == "sonnet"
    status, saved = call(base, "/api/save-rule", {"name": "invoice rule"})
    assert status == 200 and saved["name"] == "invoice_rule"
    status, spend = call(base, "/api/spending")
    assert status == 200 and "invoice_rule" in spend["workloads"] and "__benchmark__" not in spend["workloads"]


def test_dashboard_refuses_requests_from_other_sites(server):
    base, _ = server
    status, _ = call(base, "/api/benchmark", {"example": "invoices"}, header=False)
    assert status == 403
