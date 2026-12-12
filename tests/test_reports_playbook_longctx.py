"""The playbook and long-context questions in the cost report and the audit (roadmap item 15). Fake models only."""

from thrift_router import Thrift, ledger, longctx, paths, playbook
from thrift_router.demo_client import DemoClient


def report():
    cfg = paths.load_config()
    return ledger.build_report(cfg["prices_usd_per_million_tokens"], cfg["budget"])


def test_report_shows_playbook_full_vs_retrieved_and_how_often_it_was_used(tmp_path):
    root = playbook.init(tmp_path / "pb")
    playbook.add("ClassRoar CSV rules", "Multi-answer cells are quoted, like \"1,3\".", root=root)
    t = Thrift(client=DemoClient(), demo=True)
    t.ask("ClassRoar CSV multi-answer cells?", model="haiku", try_once=True)
    t.ask("Weather in Paris?", model="haiku", try_once=True)
    text = report()
    assert "📒 PLAYBOOK" in text and "Loaded in full" in text and "with retrieval" in text
    assert "Requests that used playbook notes: 1 of 2" in text


def test_report_groups_long_context_questions_by_mode():
    t = Thrift(client=DemoClient(), demo=True)
    docs = [("a.md", "Boundary testing checks 17, 18, 65 and 66."), ("b.md", "HTML labels need a for attribute.")]
    longctx.run(t, docs, "Which values?", mode="long")
    longctx.run(t, docs, "Which values?", mode="retrieve")
    text = report()
    assert "📚 LONG-CONTEXT QUESTIONS" in text and "long      1 question(s)" in text and "retrieve  1 question(s)" in text


def test_a_fallback_is_reported_as_retrieval(monkeypatch):
    t = Thrift(client=DemoClient(), demo=True)
    real, n = t._call, {"i": 0}

    def call(*a, **k):
        n["i"] += 1
        if n["i"] == 1:
            raise ValueError("prompt is too long")
        return real(*a, **k)
    monkeypatch.setattr(t, "_call", call)
    longctx.run(t, [("a.md", "text")], "q", mode="long")
    d = ledger.report_data(paths.load_config()["prices_usd_per_million_tokens"], {})
    assert list(d["reads"]) == ["retrieve"]


def test_audit_mentions_the_playbook(tmp_path):
    from thrift_router.audit.report import run_audit
    root = playbook.init(tmp_path / "pb")
    playbook.add("Note", "Some know-how.", root=root)
    (tmp_path / "proj").mkdir()
    data = run_audit(tmp_path / "proj", do_measure=False, on_event=lambda m: None)
    assert any("Thrift playbook" in w and "with retrieval" in w for w in data["why"])
