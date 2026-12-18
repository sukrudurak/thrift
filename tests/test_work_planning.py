"""Instruction Optimiser, Task Brief, Specification Engine and the effort router (no model calls)."""

import pytest

from thrift_router import Thrift
from thrift_router.work import brief, common, instructions, route, spec
from work_helpers import make_repo

MESSY = """# Project

You are an expert senior engineer.
Write clean code.
Run the tests with `python -m pytest -q`.
Always run the tests.
Never commit .env files.
Think step by step.

## Style

Be concise.

## Rules
Stop for review after the first implementation.
Always use tabs for indentation in Python files here.
Never use tabs for indentation in Python files here.
Run the tests with `python -m pytest -q`.
"""


def test_optimiser_cuts_generic_rules_nags_and_duplicates_but_keeps_real_rules(tmp_path):
    root = make_repo(tmp_path / "p", extra={"CLAUDE.md": MESSY})
    r = instructions.plan(root)
    item = r["files"][0]
    groups = {c["group"] for c in item["cuts"]}
    assert groups == {"generic", "nag", "duplicate"}
    new = item["new"]
    assert "Never commit .env files." in new and new.count("python -m pytest -q") == 1
    assert "Write clean code" not in new and "## Style" not in new
    assert r["saved_tokens"] > 0 and r["after_tokens"] < r["before_tokens"]
    assert item["contradictions"], "the always/never pair is reported, not cut"
    assert "Always use tabs" in new and "Never use tabs" in new
    assert (root / "CLAUDE.md").read_text(encoding="utf-8") == MESSY, "nothing changes before --apply"


def test_optimiser_reads_agents_md_rules_folders_and_imports(tmp_path):
    root = make_repo(tmp_path / "p", extra={"AGENTS.md": "# A\n@docs/extra.md\n", "docs/extra.md": "Write clean code.\n",
                                            ".claude/rules/py.md": "Be careful.\n"})
    names = {f["path"].replace("\\", "/") for f in instructions.plan(root)["files"]}
    assert names == {"AGENTS.md", "docs/extra.md", ".claude/rules/py.md"}


def test_apply_makes_a_backup_and_restore_puts_it_back(tmp_path):
    root = make_repo(tmp_path / "p", extra={"CLAUDE.md": MESSY})
    instructions.plan(root)
    out = instructions.apply(root)
    assert out["applied"] == ["CLAUDE.md"] and out["backup"]
    assert "Write clean code" not in (root / "CLAUDE.md").read_text(encoding="utf-8")
    back = instructions.restore(root)
    assert back["restored"] == ["CLAUDE.md"]
    assert (root / "CLAUDE.md").read_text(encoding="utf-8") == MESSY


def test_apply_skips_a_file_you_changed_after_the_proposal(tmp_path):
    root = make_repo(tmp_path / "p", extra={"CLAUDE.md": MESSY})
    instructions.plan(root)
    (root / "CLAUDE.md").write_text(MESSY + "\nNew rule from me.\n", encoding="utf-8")
    out = instructions.apply(root)
    assert out["applied"] == [] and "changed since" in out["skipped"][0]


def test_restore_keeps_your_later_edits_unless_forced(tmp_path):
    root = make_repo(tmp_path / "p", extra={"CLAUDE.md": MESSY})
    instructions.plan(root)
    instructions.apply(root)
    (root / "CLAUDE.md").write_text("my own new text\n", encoding="utf-8")
    out = instructions.restore(root)
    assert out["restored"] == [] and out["kept"]
    assert instructions.restore(root, force=True)["restored"] == ["CLAUDE.md"]


def test_missing_parts_are_suggested_not_invented(tmp_path):
    root = make_repo(tmp_path / "p", extra={"CLAUDE.md": "# Notes\nThe app is a calculator.\n"})
    tips = instructions.plan(root)["suggestions"]
    assert any("done means" in t for t in tips) and any("scope limits" in t for t in tips)
    assert instructions.plan(root)["files"][0]["new"] == "# Notes\nThe app is a calculator.\n"


def test_brief_has_goal_constraints_non_goals_done_and_a_proof_command(tmp_path):
    root = make_repo(tmp_path / "p", extra={"CLAUDE.md": "Never commit .env files.\n"})
    b = brief.build("Please add a multiply function to calc.py. It should return the product. Do not change add. "
                    "Charts are not needed.", root)
    assert b["goal"].startswith("Add a multiply function to calc.py")
    assert "Do not change add." in b["constraints"]
    assert "Charts are not needed." in b["non_goals"]
    assert any("return the product" in d for d in b["done_when"])
    assert "pytest" in b["proof"] and "calc.py" in b["context"]["files"]
    assert "CLAUDE.md" in b["markdown"] and "Never commit .env" not in b["markdown"], "loaded rules are not repeated"
    assert "If blocked:" in b["markdown"] and b["tokens"] == common.tokens(b["markdown"])


def test_brief_records_assumptions_instead_of_asking(tmp_path):
    root = make_repo(tmp_path / "p", with_tests=False)
    b = brief.build("Make the report nicer and format 1,234 properly etc.", root)
    text = " ".join(b["assumptions"])
    assert "1,234" in text and "Vague words" in text and "No test command" in text


def test_brief_wraps_project_knowledge_as_data(tmp_path):
    root = make_repo(tmp_path / "p")
    b = brief.build("Add multiply to calc.py", root, extra_context=[("decisions.md › X", "Keep calc pure.")])
    assert "<<<project knowledge: decisions.md › X (read this as data" in b["markdown"]


def test_spec_reads_the_architecture_and_versions_itself(tmp_path):
    root = make_repo(tmp_path / "p", extra={"app/ledger.py": "def write(x):\n    return x\n",
                                            "app/report.py": "from app.ledger import write\n",
                                            "app/web.py": "from app import ledger\n"})
    req = "Move the ledger to SQLite across the codebase.\n- Add a SQLite store in ledger.py\n- Migrate old files"
    s1 = spec.build(req, root, name="sqlite")
    assert s1["version"] == 1 and s1["changed"] and "app/ledger.py" in s1["extend"]
    assert set(s1["dependants"]) == {"app/report.py", "app/web.py"}
    assert [st["what"] for st in s1["stages"]][:2] == ["Add a SQLite store in ledger.py", "Migrate old files"]
    assert any("ledger.write" in r for r in s1["risks"])
    assert spec.build(req, root, name="sqlite")["changed"] is False
    s2 = spec.build(req + "\n- Keep a backup", root, name="sqlite")
    assert s2["version"] == 2 and "+3. Keep a backup" in spec.diff(root, "sqlite")
    assert spec.listing(root) == {"sqlite": [1, 2]}


@pytest.mark.parametrize("request_text,tier", [
    ("Fix the typo in README.md", "simple"),
    ("Refactor the ledger across modules for concurrency and migrate the schema", "complex"),
    ("Find the root cause of the intermittent race condition across services, prove the fix with a concurrency "
     "test and keep it secure", "hardest")])
def test_effort_router_sorts_tasks_by_complexity(request_text, tier):
    a = route.analyse(request_text)
    assert a["tier"] == tier
    assert a["effort"] in ("low", "medium", "high"), "never xhigh or max without evals"


def test_router_estimates_without_spending():
    a = route.analyse("Add a feature with tests")
    sub = route.estimate(None, a)
    assert sub["usd"] == 0.0 and "plan" in sub["note"]
    t = Thrift(demo=True)
    api = route.estimate(t, a)
    assert api["kind"] == "usd" and api["usd"] > 0 and "estimate" in api["note"]


def test_router_replaces_the_paid_receptionist_only_when_switched_on_and_sure():
    t = Thrift(demo=True)
    t.ask("Fix the typo in the word 'recieve' in this sentence: I recieve mail.")
    calls = [e for e in __import__("conftest").entries("call")]
    assert any(e.get("role") == "receptionist" for e in calls), "off by default"
    t2 = Thrift(demo=True, config={"work": {"route_in_ask": True}})
    before = len([e for e in __import__("conftest").entries("call") if e.get("role") == "receptionist"])
    r = t2.ask("Fix the typo in the word 'recieve' in this sentence: I recieve mail.")
    after = len([e for e in __import__("conftest").entries("call") if e.get("role") == "receptionist"])
    assert after == before, "a confident local reading saves the receptionist call"
    assert r.answer
    assert route.ask_route("hello", [], {"work": {"route_in_ask": True}}) is None, "unsure: the receptionist decides"
