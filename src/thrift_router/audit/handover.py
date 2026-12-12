"""
handover.py - Long-session handover for Claude Code (roadmap item 6c).

Builds an editable Markdown handover from a Claude Code session log so you can continue in a
fresh session without re-explaining. Zero model calls: it is assembled from what is in the log
(your requests, the files changed and read, Claude's last reply and any /compact summary). It is
not an AI-written summary. The existing session is left as it is.

The handover holds conversation text, so it is saved only on this computer, in Thrift's data
folder, and nothing is sent anywhere.
"""

import json
import time
from collections import Counter
from pathlib import Path

from .. import allowance, paths
from .setup import project_transcript_dirs

CHANGE_TOOLS = ("Edit", "MultiEdit", "Write", "NotebookEdit")
LIMITS = {"goal": 800, "request": 500, "reply": 1500, "summary": 2000}


def _clip(text, n):
    text = text.strip()
    return text if len(text) <= n else text[:n].rstrip() + " …"


def _user_text(row):
    """A request you typed (not a tool result, a command wrapper or a system note)."""
    if row.get("type") != "user" or row.get("isMeta") or row.get("isCompactSummary"):
        return None
    content = (row.get("message") or {}).get("content")
    if isinstance(content, list):
        if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
            return None
        content = "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    if not isinstance(content, str) or not content.strip():
        return None
    if content.lstrip().startswith(("<command-", "<local-command", "<system-reminder")):
        return None
    return content


def read_log(path):
    goal, requests, replies, summary = None, [], [], None
    changed, reads = [], Counter()
    for raw in Path(path).read_text(encoding="utf-8", errors="ignore").splitlines():
        try:
            row = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if row.get("isCompactSummary"):
            content = (row.get("message") or {}).get("content")
            summary = content if isinstance(content, str) else \
                "\n".join(b.get("text", "") for b in content or [] if isinstance(b, dict))
            continue
        text = _user_text(row)
        if text:
            goal = goal or text
            requests.append(text)
            continue
        if row.get("type") != "assistant":
            continue
        blocks = (row.get("message") or {}).get("content") or []
        said = "\n".join(b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text").strip()
        if said:
            replies.append(said)
        for b in blocks:
            if not (isinstance(b, dict) and b.get("type") == "tool_use"):
                continue
            target = (b.get("input") or {}).get("file_path") or (b.get("input") or {}).get("notebook_path")
            if not target:
                continue
            if b.get("name") in CHANGE_TOOLS and target not in changed:
                changed.append(target)
            elif b.get("name") == "Read":
                reads[target] += 1
    return {"goal": goal, "requests": requests, "last_reply": replies[-1] if replies else None,
            "summary": summary, "changed": changed, "read": [f for f, _ in reads.most_common() if f not in changed]}


def find_log(project=".", session=None, transcript=None):
    """The session log to use: one you name, the session the status line saw, or the newest here."""
    if transcript:
        return Path(transcript)
    sessions = allowance.load_readings().get("sessions") or {}
    if session:
        match = next((v for k, v in sessions.items() if k.startswith(session)), None)
        if match and match.get("transcript_path"):
            return Path(match["transcript_path"])
        for folder in project_transcript_dirs(project):
            for f in folder.glob(f"{session}*.jsonl"):
                return f
        return None
    logs = [f for folder in project_transcript_dirs(project) for f in folder.glob("*.jsonl")]
    return max(logs, key=lambda f: f.stat().st_mtime) if logs else None


def build(log):
    d = read_log(log)
    lines = ["# Handover: continuing from an earlier Claude Code session", "",
             "> Made by Thrift from the session log with zero model calls. Edit it before you use it: "
             "remove anything that's no longer true and fill in the next action.", ""]
    lines += ["## Goal", "", _clip(d["goal"], LIMITS["goal"]) if d["goal"] else "(write the goal here)", ""]
    recent = [r for r in d["requests"][1:]][-3:]
    if recent:
        lines += ["## What I asked for most recently", ""] + [f"- {_clip(r, LIMITS['request'])}" for r in recent] + [""]
    if d["summary"]:
        lines += ["## Summary from Claude Code's last /compact", "", _clip(d["summary"], LIMITS["summary"]), ""]
    lines += ["## Files changed", ""] + ([f"- `{f}`" for f in d["changed"]] or ["(none)"]) + [""]
    if d["read"]:
        lines += ["## Files read (most often first)", ""] + [f"- `{f}`" for f in d["read"][:8]] + [""]
    if d["last_reply"]:
        lines += ["## Where Claude left off", "", _clip(d["last_reply"], LIMITS["reply"]), ""]
    lines += ["## Next action", "", "(write the next step here)", ""]
    return "\n".join(lines), d


def save(text, log):
    folder = paths.data_dir() / "handovers"
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / f"{Path(log).stem[:8]}-{time.strftime('%Y%m%d-%H%M%S')}.md"
    out.write_text(text, encoding="utf-8")
    return out


# ---------------------------------------------------------------- warning settings

def settings():
    try:
        return json.loads(paths.read_text_shared(allowance.session_settings_path()))
    except (OSError, ValueError):
        return {}


def _save_settings(data):
    paths.atomic_write_text(allowance.session_settings_path(), json.dumps(data, indent=2))
    return data


def warn_at(percent):
    """Warn when a session's context reaches this percentage (None: never warn)."""
    return _save_settings({**settings(), "warn_context_percent": percent})


def dismiss(session=None):
    """Hide the warning for one session (the newest one the status line saw, by default)."""
    sessions = allowance.load_readings().get("sessions") or {}
    if session:
        sid = next((k for k in sessions if k.startswith(session)), session)
    else:
        sid = max(sessions, key=lambda k: sessions[k]["observed_at"]) if sessions else None
    if not sid:
        return None
    data = settings()
    dismissed = [s for s in data.get("dismissed", []) if s in sessions or s == sid][-50:]
    if sid not in dismissed:
        dismissed.append(sid)
    _save_settings({**data, "dismissed": dismissed})
    return sid
