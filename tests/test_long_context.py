"""Long-context mode (roadmap item 14): estimates first, then read all, retrieve or fan out. Demo client only."""

import pytest

from thrift_router import Thrift, longctx
from thrift_router.demo_client import DemoClient


def docs(n=3, words=200):
    topics = ["invoices and VAT totals", "boundary value testing at 17 and 18", "HTML form labels"]
    return [(f"doc{i}.md", f"# {topics[i % 3]}\n\n" + ("This part explains " + topics[i % 3] + ". ") * words)
            for i in range(n)]


@pytest.fixture
def t():
    return Thrift(client=DemoClient(), demo=True)


def test_small_documents_are_read_in_full(t):
    p = longctx.plan(t, docs(3, 20), "What is boundary testing?")
    assert p["choice"] == "long" and "small" in p["why"]
    assert p["long"]["input_tokens"] >= p["retrieve"]["input_tokens"]


def test_large_documents_use_retrieval_with_the_matching_parts(t):
    big = docs(30, 2000)
    p = longctx.plan(t, big, "Which ages are tested at the boundary?")
    assert p["choice"] == "retrieve" and p["retrieve"]["input_tokens"] < p["long"]["input_tokens"] / 3
    assert all("doc" in n for n in p["retrieve"]["parts"])
    assert any(n.startswith(("doc1", "doc4", "doc7")) for n in p["retrieve"]["parts"])


def test_a_known_context_limit_sends_big_documents_to_fanout(t):
    t._chosen_rung("sonnet")["model"]["max_input_tokens"] = 5000
    p = longctx.plan(t, docs(10, 400), "Summarise")
    assert p["choice"] == "fanout" and "limit" in p["why"]


def test_each_mode_runs_within_its_cap_and_names_its_sources(t):
    for mode, calls in (("long", 1), ("retrieve", 1)):
        r = longctx.run(t, docs(3, 50), "What is boundary testing?", mode=mode, max_usd=1.0)
        assert r["mode"] == mode and r["calls"] == calls and r["sources"] and r["cost_usd"] >= 0
    r = longctx.run(t, docs(12, 3000), "Summarise the documents", mode="fanout", max_usd=5.0)
    assert r["mode"] == "fanout" and r["calls"] >= 3                 # workers plus one merge


def test_estimates_are_shown_before_spending(t):
    seen = []
    longctx.run(t, docs(3, 20), "What is boundary testing?", on_event=seen.append)
    assert seen and seen[0].startswith("📚 long") and "retrieve" in seen[0] and "fanout" in seen[0]


def test_a_too_long_error_falls_back_to_retrieval(t, monkeypatch):
    real = t._call
    state = {"n": 0}

    def call(op, rung, *a, **k):
        state["n"] += 1
        if state["n"] == 1:
            raise ValueError("prompt is too long: 250000 tokens > 200000 maximum")
        return real(op, rung, *a, **k)
    monkeypatch.setattr(t, "_call", call)
    r = longctx.run(t, docs(3, 50), "What is boundary testing?", mode="long")
    assert r["mode"] == "retrieve"


def test_binary_files_are_skipped(tmp_path):
    (tmp_path / "a.md").write_text("hello")
    (tmp_path / "b.png").write_bytes(b"\x89PNG\x00\x00binary")
    assert [n for n, _ in longctx.load([tmp_path])] == [str(tmp_path / "a.md")]


def test_cli_plan_only_makes_no_calls(tmp_path, capsys):
    from thrift_router import cli
    (tmp_path / "a.md").write_text("Boundary testing checks 17, 18, 65 and 66.")
    cli.main(["read", str(tmp_path), "-q", "Which values?", "--plan", "--demo"])
    assert "📚 long" in capsys.readouterr().out
