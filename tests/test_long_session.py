"""Long-session warning and handover for Claude Code (6c). Zero model calls."""

import json
import subprocess
import sys

import pytest

from thrift_router import allowance, paths
from thrift_router.audit import handover


def payload(pct, sid="abc12345-session", size=200000):
    return json.dumps({"session_id": sid, "transcript_path": "/x/t.jsonl", "cwd": "/proj",
                       "model": {"display_name": "Opus"},
                       "context_window": {"used_percentage": pct, "context_window_size": size,
                                          "total_input_tokens": int((pct or 0) * size / 100)}})


def run_wrapper(stdin, original=""):
    w = paths.data_dir() / "w.py"
    w.write_text(allowance._wrapper_text(original), encoding="utf-8")
    return subprocess.run([sys.executable, str(w)], input=stdin, capture_output=True, text=True,
                          encoding="utf-8").stdout


def test_warning_appears_only_when_the_session_is_long():
    assert run_wrapper(payload(40)) == "Opus"
    out = run_wrapper(payload(82))
    assert out.startswith("Opus\n⚠ Long session: 82% of context used.") and "thrift-router handover" in out
    sessions = allowance.load_readings()["sessions"]
    assert sessions["abc12345-session"]["context_percent"] == 82


def test_your_own_status_line_is_kept_and_the_warning_added_below():
    out = run_wrapper(payload(90), original=f'"{sys.executable}" -c "print(\'my line\')"')
    assert out.splitlines()[0] == "my line" and out.splitlines()[1].startswith("⚠ Long session")


def test_dismiss_and_off_hide_the_warning():
    run_wrapper(payload(90))
    assert handover.dismiss() == "abc12345-session"
    assert "Long session" not in run_wrapper(payload(95))
    assert "Long session" in run_wrapper(payload(95, sid="other-session"))   # only that one session
    handover.warn_at(None)
    assert "Long session" not in run_wrapper(payload(99, sid="third"))


def test_missing_percent_is_worked_out_from_tokens_and_bad_input_never_breaks():
    raw = json.dumps({"session_id": "s1", "model": {"display_name": "Opus"},
                      "context_window": {"used_percentage": None, "total_input_tokens": 150000,
                                         "context_window_size": 200000}})
    assert "75% of context" in run_wrapper(raw)
    assert run_wrapper("not json") == "Claude"


def test_setup_refreshes_an_older_wrapper(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    allowance.setup()
    allowance.wrapper_path().write_text("# an older version")
    allowance.setup()                                              # already installed: rewritten
    assert "SESSION_SETTINGS" in allowance.wrapper_path().read_text()


def log_rows():
    def user(text, **k):
        return {"type": "user", "message": {"role": "user", "content": text}, **k}

    def tool(name, path):
        return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": name + path, "name": name,
                                                              "input": {"file_path": path}}]}}

    def said(text):
        return {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}
    return [user("Build a CSV importer for ClassRoar that keeps answer keys."),
            user("<command-name>/clear</command-name>"),
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t", "content": "x"}]}},
            tool("Read", "/p/importer.py"), tool("Read", "/p/importer.py"), tool("Edit", "/p/importer.py"),
            tool("Read", "/p/README.md"),
            {"type": "user", "isCompactSummary": True, "message": {"content": "Earlier we chose the csv module."}},
            user("Now add tests for quoted \"1,3\" values."),
            said("Added tests. Next: run them on Windows.")]


def test_handover_is_built_from_the_log_only(tmp_path):
    log = tmp_path / "abcdef12.jsonl"
    log.write_text("\n".join(json.dumps(r) for r in log_rows()))
    text, d = handover.build(log)
    assert "## Goal\n\nBuild a CSV importer for ClassRoar" in text
    assert "- Now add tests for quoted \"1,3\" values." in text
    assert "/clear" not in text and "tool_result" not in text               # no command wrappers or tool output
    assert "## Files changed\n\n- `/p/importer.py`" in text
    assert "`/p/README.md`" in text and text.count("/p/importer.py") == 1   # changed files aren't repeated
    assert "Earlier we chose the csv module." in text and "Next: run them on Windows." in text
    assert "zero model calls" in text and "## Next action" in text


def test_handover_cli_saves_locally(tmp_path, capsys):
    from thrift_router import cli
    log = tmp_path / "abcdef12.jsonl"
    log.write_text("\n".join(json.dumps(r) for r in log_rows()))
    cli.main(["handover", "--transcript", str(log)])
    out = capsys.readouterr().out
    saved = list((paths.data_dir() / "handovers").glob("abcdef12-*.md"))
    assert len(saved) == 1 and "Saved on this computer only" in out


def test_session_cli(capsys):
    from thrift_router import cli
    run_wrapper(payload(88))
    cli.main(["session", "status"])
    assert "abc12345" in capsys.readouterr().out
    cli.main(["session", "warn", "--at", "60"])
    assert handover.settings()["warn_context_percent"] == 60
    cli.main(["session", "dismiss"])
    assert "abc12345-session" in handover.settings()["dismissed"]


def test_status_after_setup_does_not_ask_for_setup_again(monkeypatch, capsys):
    """Live trial 2: right after setup, `session status` told the user to set it up."""
    from thrift_router import allowance, cli
    monkeypatch.setattr(allowance, "setup_plan", lambda: {"already_installed": True})
    monkeypatch.setattr(allowance, "load_readings", lambda: {"sessions": {}})
    cli.session_main(["status"])
    out = capsys.readouterr().out
    assert "The status line is set up" in out and "Set up the status line with" not in out
