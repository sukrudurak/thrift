"""Create a benchmark from an audit finding (roadmap item 8). Offline."""

import json

import pytest

from thrift_router import Thrift
from thrift_router.audit import draft
from thrift_router.benchmark import load_spec, run_benchmark
from thrift_router.demo_client import DemoClient

MODEL_FINDING = {"check": 2, "issue": "Top model on repeated work with checkable output", "where": "app/grade.py:42",
                 "evidence": "model claude-opus-5-5 in grade(), once per item in a loop; the output is parsed or "
                             "validated, so a cheaper model can be tested objectively.",
                 "missing": "how often it runs and what it costs per month", "kind": "investigate"}


def test_ids_are_stable_and_ignore_the_evidence_wording():
    a = draft.finding_id(MODEL_FINDING)
    b = draft.finding_id({**MODEL_FINDING, "evidence": "different words"})
    assert a == b and a.startswith("F-") and len(a) == 10
    assert a != draft.finding_id({**MODEL_FINDING, "where": "app/grade.py:43"})


def test_draft_marks_observed_inferred_and_needs_input(tmp_path):
    folder, spec = draft.write(MODEL_FINDING, tmp_path / "d")
    fields = spec["_draft"]["fields"]
    assert spec["baseline"]["model"] == "claude-opus-5-5" and fields["baseline.model"] == "observed"
    assert fields["checks"].startswith("inferred") and spec["checks"] == ["json"]
    assert fields["inputs"].startswith("needs your input") and fields["volume_per_month"].startswith("needs")
    assert spec["critical_checks"] == ["expected"]
    lines = (folder / "inputs.jsonl").read_text().splitlines()
    assert len(lines) == 3 and all(draft.PLACEHOLDER in x for x in lines)
    text = draft.to_text(folder, spec)
    assert "👁️ observed" in text and "✍️ needs your input" in text and "nothing was spent" in text


def test_a_draft_never_overwrites(tmp_path):
    draft.write(MODEL_FINDING, tmp_path / "d")
    with pytest.raises(ValueError, match="already exists"):
        draft.write(MODEL_FINDING, tmp_path / "d")


def test_only_model_choice_findings_become_benchmarks():
    with pytest.raises(ValueError, match="code change"):
        draft.build({**MODEL_FINDING, "check": 3, "issue": "Long fixed prompt without prompt caching"})


def test_a_model_the_audit_couldnt_see_needs_your_input():
    spec, _ = draft.build({**MODEL_FINDING, "evidence": "anthropic: `client.messages.create(**kw)`"})
    assert spec["_draft"]["fields"]["baseline.model"] == "needs your input"


def test_a_draft_with_placeholders_wont_spend_money_but_runs_free_in_demo(tmp_path):
    folder, _ = draft.write(MODEL_FINDING, tmp_path / "d")
    spec = load_spec(str(folder / "bench.json"))
    live = Thrift(client=DemoClient())   # not demo mode: would be paid
    with pytest.raises(ValueError, match="still a draft"):
        run_benchmark(spec, thrift=live, out=tmp_path / "run", on_event=lambda m: None)
    report, _ = run_benchmark(spec, demo=True, out=tmp_path / "run2", on_event=lambda m: None)
    assert report["demo"]


def test_cli_finds_a_finding_by_its_id_start(tmp_path, capsys):
    from thrift_router import cli
    data = {"findings": [dict(MODEL_FINDING)]}
    audit = tmp_path / "data.json"
    audit.write_text(json.dumps(data))
    fid = draft.finding_id(MODEL_FINDING)
    cli.main(["benchmark", "draft", fid[:6], "--audit", str(audit), "--out", str(tmp_path / "out")])
    assert (tmp_path / "out" / "bench.json").exists() and fid in capsys.readouterr().out


def test_audit_findings_carry_ids(tmp_path):
    from thrift_router.audit.report import run_audit
    (tmp_path / "app.py").write_text("import anthropic\nc = anthropic.Anthropic()\n"
                                     "for x in items:\n    c.messages.create(model='claude-opus-5-5', max_tokens=10,"
                                     " messages=[{'role': 'user', 'content': 'classify ' + x}])\n")
    data = run_audit(tmp_path, do_measure=False, on_event=lambda m: None)
    assert all(f["id"].startswith("F-") for f in data["findings"])
