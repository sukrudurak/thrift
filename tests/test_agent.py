"""Thrift Agent (roadmap item 16): uses Thrift's own steps, keeps its thinking cheap and capped, asks first."""

import json

import pytest

from thrift_router import Thrift, agent
from thrift_router.demo_client import DemoClient

CODE = '''import json
import anthropic

client = anthropic.Anthropic()


def extract_totals(items):
    out = []
    for item in items:
        r = client.messages.create(model="claude-opus-5-5", max_tokens=300,
                                   messages=[{"role": "user", "content": "Extract the invoice total as JSON: " + item}])
        out.append(json.loads(r.content[0].text))
    return out
'''


@pytest.fixture
def project(tmp_path):
    (tmp_path / "app.py").write_text(CODE)
    return tmp_path


def quiet(m):
    pass


def test_it_stops_and_asks_for_real_examples_before_spending(project):
    t = Thrift(client=DemoClient())          # not demo: a test would be paid
    out = agent.run(t, "cut my costs", project, say=quiet)
    names = [s["step"] for s in out["steps"]]
    assert names[:3] == ["audit", "choose", "draft"] and out["stopped"] == "needs your examples"
    assert (project / f"thrift-bench-{out['steps'][1]['detail'].split()[0].lower()}" / "bench.json").exists()
    assert "benchmark" not in out


def test_in_demo_it_tests_and_reports_without_changing_anything(project):
    t = Thrift(client=DemoClient(), demo=True)
    out = agent.run(t, "cut my costs", project, demo=True, ask=None, say=quiet)
    assert "test" in [s["step"] for s in out["steps"]]
    assert out["stopped"] in ("waiting for your decision", "no rule to save", "keep your current setup")
    assert out["agent_cost_usd"] <= agent.THINK_BUDGET


def test_it_saves_a_rule_only_when_you_say_yes(project, monkeypatch):
    from thrift_router import benchmark
    t = Thrift(client=DemoClient(), demo=True)
    asked, saved = [], []
    monkeypatch.setattr(benchmark, "save_rule", lambda *a, **k: saved.append(a[0]))
    fake = {"strategy": "haiku", "status": "ok", "why": "cheaper"}
    real_run = benchmark.run_benchmark

    def run_bench(spec, **kw):
        report, folder = real_run(spec, **kw)
        report["recommendation"] = fake
        return report, folder
    monkeypatch.setattr(benchmark, "run_benchmark", run_bench)
    agent.run(t, "cut my costs", project, demo=True, ask=lambda q: asked.append(q) or False, say=quiet)
    assert asked and not saved
    agent.run(t, "cut my costs", project, demo=True, ask=lambda q: True, say=quiet)
    assert saved


def test_the_step_limit_is_kept(project):
    t = Thrift(client=DemoClient(), demo=True)
    out = agent.run(t, "cut my costs", project, max_steps=2, demo=True, say=quiet)
    assert len(out["steps"]) == 2 and out["stopped"] == "step limit reached"


def test_no_model_choice_finding_means_no_benchmark(tmp_path):
    (tmp_path / "app.py").write_text("print('hello')\n")
    out = agent.run(Thrift(client=DemoClient(), demo=True), "cut my costs", tmp_path, say=quiet)
    assert out["stopped"] == "no model-choice finding"


def test_the_cheap_model_choice_is_used_when_valid_and_ignored_when_not():
    t = Thrift(client=DemoClient(), demo=True)
    op = t._start_op("agent", cap_usd=0.05)
    findings = [{"id": f"F-{i}", "check": 2, "issue": "x", "where": f"a.py:{i}", "evidence": "e"} for i in range(3)]
    t._call = lambda *a, **k: ('{"pick": "F-2", "why": "repeats most"}', {})
    assert agent.choose(t, op, findings, quiet)[0]["id"] == "F-2"
    t._call = lambda *a, **k: ("no idea", {})
    assert agent.choose(t, op, findings, quiet)[0]["id"] == "F-0"


def test_cli_runs_without_asking_when_nobody_is_there(project, capsys):
    from thrift_router import cli
    cli.main(["agent", "--project", str(project), "--demo"])
    assert "The agent's own thinking" in capsys.readouterr().out
