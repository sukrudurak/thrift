"""The Nexus tab: who did each task, what it used, how close the run is to its limits, and ChatGPT as an
optional reviewer. Demo and fake data only: nothing is sent."""

import time

from test_dashboard import call, server  # noqa: F401  (the shared dashboard fixture)

from thrift_router import guests, nexus


def _finished(base, rid):
    for _ in range(100):
        status, run = call(base, f"/api/nexus/run?id={rid}")
        if not run["running"] and run["status"] in ("done", "paused", "failed", "stopped"):
            return run
        time.sleep(0.1)
    return run


def test_the_tab_shows_meters_tasks_and_checks_for_a_run(server):  # noqa: F811
    base, _ = server
    status, data = call(base, "/api/nexus")
    assert status == 200 and data["guests"][0]["name"] == "chatgpt" and data["guests"][0]["on"] is False
    assert "OpenAI" in data["privacy"]
    status, started = call(base, "/api/nexus/start", {"goal": "Write a Python function that adds two numbers",
                                                      "mode": "auto", "checks": ["has_code"], "max_usd": 0.5})
    run = _finished(base, started["id"])
    v = run["view"]
    assert v["tasks"] and all(t["provider"] == "Anthropic" and not t["outside"] for t in v["tasks"])
    assert v["tasks"][0]["seconds"] is not None and v["tasks"][0]["billing"] == "api"
    assert 0 <= v["spent_pct"] <= 100 and v["models_used"] >= 1 and v["max_models"] == nexus.LIMITS["max_models"]
    assert v["checks"] == [{"name": "has_code", "status": "passed", "reason": v["checks"][0]["reason"],
                            "required": True}]
    assert v["privacy"] is None and v["outside"] == [] and isinstance(v["events"], list)


def test_chatgpt_cannot_join_from_the_page_while_it_is_off(server):  # noqa: F811
    base, _ = server
    status, err = call(base, "/api/nexus/start", {"goal": "Write a function", "with": ["chatgpt"]})
    assert status == 400 and "off" in err["error"]


def test_an_outside_review_shows_its_provider_plan_use_and_the_privacy_note(monkeypatch):
    monkeypatch.setattr(guests, "settings", lambda config=None: {"chatgpt": {"backend": "codex"}})
    w = {"run_id": "nx_1", "backend": "claude-code", "guests": ["chatgpt"], "spent_usd": 0.0,
         "limits": {"max_usd": 1.0, "max_models": 3, "max_seconds": 900}, "models_attempted": ["sonnet", "chatgpt"],
         "checks": ["code_syntax"], "events": [{"at": "2026-12-13T00:00:00+00:00", "event": "started"}],
         "tasks": [{"id": "build", "title": "build by sonnet", "role": "build", "model": "sonnet", "status": "done",
                    "tokens": 900, "sent_at": "2026-12-13T00:00:00+00:00", "done_at": "2026-12-13T00:00:12+00:00"},
                   {"id": "review", "title": "review by chatgpt", "role": "review", "model": "chatgpt",
                    "status": "done", "billing": "plan", "tokens": None, "usage_unknown": True}],
         "result": {"verdict": "verified", "checks": [{"name": "code_syntax", "status": "passed", "required": True}]}}
    v = nexus.view(w)
    build, review = v["tasks"]
    assert build["provider"] == "Anthropic" and build["billing"] == "plan" and build["seconds"] == 12.0
    assert review["provider"] == "OpenAI" and review["outside"] and review["billing"] == "plan"
    assert review["usage_unknown"] and review["seconds"] is None
    assert v["outside"] == ["ChatGPT"] and "OpenAI" in v["privacy"] and "no api money" in v["plan_note"].lower()
    assert v["spent_pct"] == 0 and v["models_used"] == 2


def test_the_view_never_changes_the_run():
    w = {"run_id": "nx_2", "limits": {"max_usd": 0.5}, "spent_usd": 0.75, "tasks": [], "events": []}
    before = repr(w)
    assert nexus.view(w)["spent_pct"] == 100
    assert repr(w) == before


def _row(i, solo_ok, nexus_ok, solo_tokens, nexus_tokens, plan=True):
    def side(ok, tokens):
        return {"verdict": "verified" if ok else "failed", "cost_usd": 0.0, "cost_complete": True,
                "plan": plan, "tokens": tokens, "calls": 1 if tokens and tokens < 1500 else 2, "seconds": 1}
    return {"id": str(i), "solo": side(solo_ok, solo_tokens), "nexus": side(nexus_ok, nexus_tokens)}


def test_on_a_plan_the_benchmark_compares_tokens_not_zero_dollars():
    out = nexus.compare([_row(i, True, True, 1000, 3000) for i in range(5)], "review")
    assert out["unit"] == "tokens" and out["solo"]["tokens"] == 5000 and out["nexus"]["tokens"] == 15000
    assert out["verdict"] == "equivalent verified quality" and "5,000 tokens against 15,000 tokens" in out["why"]
    out = nexus.compare([_row(i, i < 3, True, 1000, 3000) for i in range(5)], "review")
    assert out["verdict"] == "better quality at higher cost" and "15,000 tokens" in out["why"]


def test_on_a_plan_unknown_tokens_mean_no_comparison_of_use():
    rows = [_row(i, True, True, 1000, 3000) for i in range(5)]
    rows[0]["nexus"]["tokens"] = None
    out = nexus.compare(rows, "review")
    assert out["nexus"]["used"] is None and out["verdict"] == "incomplete accounting information"


def test_api_runs_are_still_compared_in_dollars():
    rows = [_row(i, True, True, 1000, 3000, plan=False) for i in range(5)]
    for r in rows:
        r["solo"]["cost_usd"], r["nexus"]["cost_usd"] = 0.01, 0.03
    out = nexus.compare(rows, "review")
    assert out["unit"] == "usd" and out["solo"]["cost_usd"] == 0.05 and "$0.0500" in out["why"]


def test_historical_billing_in_dashboard_and_cli(server, monkeypatch):
    from thrift_router import paths
    import json
    import subprocess
    import sys

    base, _ = server
    rid = "nx-abcdef"
    file = nexus.folder() / rid / "workspace.json"
    monkeypatch.setattr(guests, "settings", lambda *a: {"chatgpt": {"backend": "codex"}})
    for primary, guest, expected in [
        ("claude-code", "api", "both subscription allowance and API billing"),
        ("api", "plan", "both subscription allowance and API billing"),
        ("api", "api", "uses API billing"),
        ("claude-code", "plan", "No API money is charged"),
        ("claude-code", None, "Billing is unknown"),
    ]:
        w = {"run_id": rid, "backend": primary, "status": "done", "goal": "offline fixture",
             "mode": "review", "guests": ["chatgpt"], "limits": {"max_usd": 1}, "spent_usd": 0,
             "decisions": [], "checks": [], "tasks": [
                 {"id": "build", "title": "build", "status": "done", "model": "sonnet"},
                 {"id": "review", "title": "review", "status": "done", "model": "chatgpt", "billing": guest}]}
        paths.atomic_write_text(file, json.dumps(w))
        status, data = call(base, f"/api/nexus/run?id={rid}")
        assert status == 200 and expected in data["view"]["plan_note"]
        assert data["view"]["tasks"][1]["billing"] == (guest or "unknown")
        out = subprocess.run([sys.executable, "-m", "thrift_router", "nexus", "status", rid],
                             capture_output=True, text=True, check=True)
        assert expected in out.stdout
