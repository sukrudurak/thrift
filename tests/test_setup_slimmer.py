"""Setup Slimmer: configured vs used, one reversible change, no changes made."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from thrift_router.audit import slimmer, xray

T0 = datetime.now(timezone.utc) - timedelta(hours=2)


@pytest.fixture
def world(tmp_path, monkeypatch):
    home = tmp_path / "home"; claude = home / ".claude"; proj = tmp_path / "proj"
    (claude / "skills" / "quiz-maker").mkdir(parents=True)
    (claude / "skills" / "quiz-maker" / "SKILL.md").write_text("---\nname: quiz-maker\ndescription: Makes quizzes from lesson notes for ClassRoar.\n---\nBody")
    (claude / "skills" / "video-editor").mkdir(parents=True)
    (claude / "skills" / "video-editor" / "SKILL.md").write_text("---\nname: video-editor\ndescription: " + "Edits long videos with many options. " * 20 + "\n---\nBody")
    proj.mkdir(); (proj / "app.py").write_text("print('hi')\n")
    (proj / "CLAUDE.md").write_text("# Project\nUse British English.\n")
    (proj / ".mcp.json").write_text(json.dumps({"mcpServers": {"figma": {}, "github": {}}}))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude)); monkeypatch.setenv("HOME", str(home))
    return proj


def session(tmp_path, tools):
    rows = []
    for i, (name, inp) in enumerate(tools):
        rows.append({"type": "assistant", "timestamp": (T0 + timedelta(seconds=i)).isoformat(),
                     "message": {"content": [{"type": "tool_use", "id": f"t{i}", "name": name, "input": inp}]}})
    f = tmp_path / f"s{len(tools)}.jsonl"
    f.write_text("\n".join(json.dumps(r) for r in rows))
    return xray.read_session(f)


def test_configured_vs_used_and_one_reversible_change(world, tmp_path):
    s = session(tmp_path, [("mcp__github__create_issue", {}), ("Skill", {"skill": "quiz-maker"})])
    before = {p: p.read_bytes() for p in world.rglob("*") if p.is_file()}
    r = slimmer.slim(world, sessions=[s])
    status = {row["name"]: row["status"] for row in r["rows"]}
    assert status["github"] == "used in 1 of 1 session(s)"
    assert status["figma"] == "no use observed in 1 session(s)"
    assert status["quiz-maker"].startswith("used") and status["video-editor"].startswith("no use observed")
    rec = r["recommendation"]
    assert rec["change"] == "MCP server 'figma'"                 # one change, MCP first
    assert "/mcp" in rec["do"] and "back on" in rec["undo"] and "Limited evidence" in rec["uncertainty"]
    assert "%" not in rec["why"]                                 # no percentage saving claimed
    assert {p: p.read_bytes() for p in world.rglob("*") if p.is_file()} == before   # nothing changed


def test_no_sessions_means_no_recommendation(world):
    r = slimmer.slim(world, sessions=[])
    assert r["recommendation"]["change"] is None and "no evidence" in r["recommendation"]["why"]
    assert all(row["status"] in ("always loaded", "can't tell (no sessions)") for row in r["rows"])


def test_skill_change_is_a_move_that_can_be_undone(world, tmp_path):
    s = session(tmp_path, [("mcp__github__x", {}), ("mcp__figma__y", {}), ("Skill", {"skill": "quiz-maker"})])
    rec = slimmer.slim(world, sessions=[s])["recommendation"]
    assert rec["change"] == "skill 'video-editor'" and "skills-off" in rec["do"] and "Move the folder back" in rec["undo"]


def test_text_report(world, tmp_path):
    s = session(tmp_path, [("mcp__github__x", {})])
    text = slimmer.to_text(slimmer.slim(world, sessions=[s]))
    assert "One change to try" in text and "no model calls" in text and "--no-measure" in text



# ---------------------------------------------------------------- review fixes (PR #2)

def test_skill_undo_uses_the_configured_claude_folder(world, tmp_path):
    s = session(tmp_path, [("mcp__github__x", {}), ("mcp__figma__y", {}), ("Skill", {"skill": "quiz-maker"})])
    rec = slimmer.slim(world, sessions=[s])["recommendation"]
    claude = world.parent / "home" / ".claude"
    assert str(claude / "skills-off") in rec["do"] and str(claude / "skills") in rec["undo"]


@pytest.fixture
def plugin_world(world, tmp_path):
    claude = world.parent / "home" / ".claude"
    plug = tmp_path / "plug"
    (plug / "commands").mkdir(parents=True); (plug / "agents").mkdir(); (plug / "skills" / "lint").mkdir(parents=True)
    (plug / "commands" / "review.md").write_text("---\ndescription: Review code\n---\n")
    (plug / "agents" / "reviewer.md").write_text("---\nname: reviewer\ndescription: Reviews\n---\n")
    (plug / "skills" / "lint" / "SKILL.md").write_text("---\nname: lint\ndescription: " + "Lints. " * 40 + "\n---\n")
    (claude / "settings.json").write_text(json.dumps({"enabledPlugins": {"tools@market": True}}))
    (claude / "plugins").mkdir()
    (claude / "plugins" / "installed_plugins.json").write_text(
        json.dumps({"plugins": {"tools@market": [{"installPath": str(plug)}]}}))
    return world


def test_namespaced_plugin_commands_and_agents_count_as_used(plugin_world, tmp_path):
    s = session(tmp_path, [("Task", {"subagent_type": "tools:reviewer"})])
    s["commands"]["tools:review"] += 1
    rows = {r["name"]: r for r in slimmer.slim(plugin_world, sessions=[s])["rows"]}
    assert rows["review"]["used_in"] == 1 and rows["reviewer"]["used_in"] == 1


def test_a_plugin_with_a_used_part_is_never_suggested_for_disabling(plugin_world, tmp_path):
    s = session(tmp_path, [("mcp__github__x", {}), ("mcp__figma__y", {}), ("Skill", {"skill": "quiz-maker"}),
                           ("Skill", {"skill": "video-editor"}), ("Task", {"subagent_type": "tools:reviewer"})])
    rec = slimmer.slim(plugin_world, sessions=[s])["recommendation"]
    assert "lint" not in (rec["change"] or "") and "review" not in (rec["change"] or "")
