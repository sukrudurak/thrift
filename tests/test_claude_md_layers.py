"""CLAUDE.md layers (roadmap item 12): the audit checks and this repo's own guard hook. Offline."""

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

from thrift_router.audit import est_tokens
from thrift_router.audit.claudemd import check_layers

REPO = Path(__file__).resolve().parent.parent


def md(path, text, imported_by=None):
    return {"path": str(path), "text": text, "tokens": est_tokens(text), "imported_by": imported_by}


def issues(findings):
    return [f["issue"] for f in findings]


def test_long_claude_md_by_lines(tmp_path):
    text = "\n".join(f"- short rule {i}" for i in range(230))
    assert "CLAUDE.md over 200 lines" in issues(check_layers([md(tmp_path / "CLAUDE.md", text)], tmp_path))
    short = "\n".join(f"- rule {i}" for i in range(50))
    assert not check_layers([md(tmp_path / "CLAUDE.md", short)], tmp_path)


def test_large_import(tmp_path):
    f = check_layers([md(tmp_path / "docs/api.md", "word " * 6000, imported_by="CLAUDE.md")], tmp_path)
    assert "Large @import in CLAUDE.md" in issues(f)


def test_procedure_should_be_a_skill(tmp_path):
    text = "# Release\n" + "\n".join(f"{i}. do step {i}" for i in range(1, 7))
    assert "Step-by-step procedure in an always-loaded file" in issues(check_layers([md(tmp_path / "CLAUDE.md", text)], tmp_path))


def test_never_rules_should_be_hooks_or_deny_rules(tmp_path):
    f = check_layers([md(tmp_path / "CLAUDE.md", "- Never commit the .env file.\n- Be kind.")], tmp_path)
    assert "\"Never do X\" rules that could be enforced" in issues(f)


def test_contradictions(tmp_path):
    text = "- Always run the full test suite before committing changes\n- Never run the full test suite before committing"
    assert "Possibly contradicting instructions" in issues(check_layers([md(tmp_path / "CLAUDE.md", text)], tmp_path))


def test_rules_without_paths_and_long_skills(tmp_path):
    (tmp_path / ".claude/rules").mkdir(parents=True)
    (tmp_path / ".claude/rules/py.md").write_text("# Python\n- use type hints\n")
    (tmp_path / ".claude/rules/ok.md").write_text("---\npaths: [\"src/**\"]\n---\n- fine\n")
    (tmp_path / ".claude/skills/big").mkdir(parents=True)
    (tmp_path / ".claude/skills/big/SKILL.md").write_text("line\n" * 600)
    f = check_layers([], tmp_path)
    assert issues(f).count("Rule file without a paths field") == 1 and "Long skill file" in issues(f)


def test_local_file_must_be_ignored(tmp_path):
    (tmp_path / ".git").mkdir()
    (tmp_path / "CLAUDE.local.md").write_text("my notes")
    assert "CLAUDE.local.md isn't in .gitignore" in issues(check_layers([], tmp_path))
    (tmp_path / ".gitignore").write_text("CLAUDE.local.md\n")
    assert not check_layers([], tmp_path)


def test_memory_near_its_limit(tmp_path):
    text = "\n".join(f"- memory line {i}" for i in range(190))
    assert "Auto memory near its loading limit" in issues(check_layers([md(tmp_path / "MEMORY.md", text)], tmp_path))


def test_this_repo_follows_its_own_advice():
    claude = REPO / "CLAUDE.md"
    files = [md(claude, claude.read_text(encoding="utf-8")),
             md(REPO / "docs/now.md", (REPO / "docs/now.md").read_text(encoding="utf-8"), imported_by=str(claude))]
    found = issues(check_layers(files, REPO))
    assert "CLAUDE.md over 200 lines" not in found and "Rule file without a paths field" not in found
    assert "Step-by-step procedure in an always-loaded file" not in found
    for skill in ("release", "add-check", "run-audit"):
        assert (REPO / ".claude/skills" / skill / "SKILL.md").exists()
    assert "CLAUDE.local.md" in (REPO / ".gitignore").read_text()


def load_guard():
    spec = importlib.util.spec_from_file_location("guard", REPO / ".claude/hooks/guard.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("event, blocked", [
    ({"tool_name": "Read", "tool_input": {"file_path": "/p/.env"}}, True),
    ({"tool_name": "Read", "tool_input": {"file_path": "/p/.env.example"}}, False),
    ({"tool_name": "Edit", "tool_input": {"file_path": "/p/.env.local"}}, True),
    ({"tool_name": "Read", "tool_input": {"file_path": "/p/README.md"}}, False),
    ({"tool_name": "Bash", "tool_input": {"command": "python -m twine upload dist/*"}}, True),
    ({"tool_name": "Bash", "tool_input": {"command": "git add .env"}}, True),
    ({"tool_name": "Bash", "tool_input": {"command": "python -m pytest -q"}}, False),
])
def test_guard_decisions(event, blocked):
    assert (load_guard().decide(event) is not None) == blocked


def test_guard_blocks_a_commit_with_a_key_or_env_file(tmp_path):
    guard = load_guard()
    run = lambda *a: subprocess.run(["git", *a], cwd=tmp_path, capture_output=True, check=True)
    run("init", "-q")
    (tmp_path / "app.py").write_text('KEY = "sk-ant-' + "a" * 30 + '"\n')
    run("add", "app.py")
    commit = {"tool_name": "Bash", "tool_input": {"command": "git commit -m x"}}
    assert "API key" in guard.decide(commit, tmp_path)
    run("reset", "-q")
    (tmp_path / ".env").write_text("X=1\n")
    run("add", "-f", ".env")
    assert ".env" in guard.decide(commit, tmp_path)


def test_guard_speaks_claude_code_hook_json(tmp_path):
    import sys
    event = {"tool_name": "Read", "tool_input": {"file_path": ".env"}, "cwd": str(tmp_path)}
    out = subprocess.run([sys.executable, str(REPO / ".claude/hooks/guard.py")], input=json.dumps(event),
                         capture_output=True, text=True).stdout
    assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "deny"
    ok = subprocess.run([sys.executable, str(REPO / ".claude/hooks/guard.py")],
                        input=json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}}),
                        capture_output=True, text=True)
    assert ok.returncode == 0 and ok.stdout == ""


def test_settings_file_is_valid():
    data = json.loads((REPO / ".claude/settings.json").read_text())
    assert data["permissions"]["deny"] and data["hooks"]["PreToolUse"][0]["hooks"][0]["type"] == "command"
