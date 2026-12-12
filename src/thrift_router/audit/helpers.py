"""
helpers.py - Cheaper helpers (roadmap item 4).

Writes a small set of Claude Code subagents so a Pro or Max user can hand simple work to a
cheaper model without an API key:

  quick-edit     Haiku    small, well-specified edits
  feature-work   Sonnet   ordinary feature work and bug fixes
  deep-review    Opus     read-only reviews of risky changes

Claude Code reads subagents from .claude/agents/ (this project) or ~/.claude/agents/ (all
projects). Each file sets its own model, so work handed to quick-edit runs on Haiku even when
the main session uses Opus.

Offline and reversible: the default is a preview. --write creates only files that don't exist,
never overwrites, and records what it wrote in a small manifest so --remove deletes exactly
those files (and only if you haven't edited them).
"""

import hashlib
import json
from pathlib import Path

from . import setup
from .scan import list_files
from .xray import read_sessions

MANIFEST = ".thrift-helpers.json"
HELPER_FILES = {"quick-edit.md", "feature-work.md", "deep-review.md"}

HELPERS = [
    {
        "name": "quick-edit",
        "model": "haiku",
        "tools": "Read, Edit, Write, Grep, Glob, Bash",
        "description": ("Use for small, well-specified changes: a typo, a rename, a one-function fix, formatting, "
                        "a config value, a simple test. Not for design decisions or changes across many files."),
        "body": """You make small, well-specified code changes quickly and carefully.

- Do exactly the change asked for. Don't refactor, rename or tidy anything else.
- Read only the parts of files you need.
- If the task needs a design decision, touches more than about three files, or the request is unclear,
  stop and say so in one or two sentences instead of guessing. The main session will take it back.
- After the change, run the narrowest relevant check (one test file, a linter on one file) if there is one.
- Reply with what you changed (files and one line each) and the result of the check.""",
    },
    {
        "name": "feature-work",
        "model": "sonnet",
        "tools": None,  # all tools, like the main session
        "description": ("Use for ordinary feature work and bug fixes that need several steps: reading code, "
                        "editing a few files and running tests. The default helper for most coding tasks."),
        "body": """You build features and fix bugs in this project.

- Understand the relevant code before changing it, then make the smallest change that does the job.
- Follow the project's existing style, structure and tests.
- Run the relevant tests and fix what you broke.
- If you find a problem outside the task, mention it; don't fix it unasked.
- Reply with a short summary: what changed, which files, test results, and anything left open.""",
    },
    {
        "name": "deep-review",
        "model": "opus",
        "tools": "Read, Grep, Glob",  # no Bash: a shell could change files, so the reviewer can't
        "description": ("Use for careful read-only review of risky changes: security, money or data handling, "
                        "concurrency, migrations, public APIs, or a bug that cheaper attempts haven't fixed."),
        "body": """You review code carefully. You do not edit files.

- Look for real defects: wrong behaviour, data loss, security holes, race conditions, missing error handling,
  and tests that don't test what they claim.
- For each finding give the file and line, a concrete failing case, and the smallest fix.
- Rank findings by severity. Say plainly when you found nothing serious.
- You can read and search files but not run commands. If a test run or a diff would settle a question,
  say which command the main session should run.""",
    },
]


def _content(h):
    # quoted: a plain YAML value can't contain ": ", and descriptions often do
    lines = ["---", f"name: {h['name']}", f"description: {json.dumps(h['description'])}"]
    if h["tools"]:
        lines.append(f"tools: {h['tools']}")
    lines += [f"model: {h['model']}", "---", "", h["body"], "",
              "<!-- Written by Thrift (thrift-router helpers). Edit freely; `thrift-router helpers --remove` "
              "deletes it only while unchanged. -->", ""]
    return "\n".join(lines)


def _hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def agents_dir(project, scope="project"):
    return (setup.claude_home() / "agents") if scope == "user" else (Path(project).resolve() / ".claude" / "agents")


def _evidence(sessions):
    """What the sampled sessions show, in plain counts (no allowance shares)."""
    if not sessions:
        return None
    edits = sum(s["tools"].get(t, 0) for s in sessions for t in ("Edit", "MultiEdit", "Write"))
    delegated = sum(s["tools"].get(t, 0) for s in sessions for t in ("Task", "Agent"))
    return {"sessions": len(sessions), "edits": edits, "delegated": delegated}


def plan(project=".", scope="project", sessions=None, days=14):
    """What --write would do. Offline: reads files and session logs, changes nothing."""
    project = Path(project).resolve()
    folder = agents_dir(project, scope)
    # plugin agents are namespaced (plugin:name), so they never clash; a user install only looks at user agents
    sources = ("user",) if scope == "user" else ("user", "project")
    configured = {it["name"] for it in setup.inventory(project, list_files(project))["items"]
                  if it["kind"] == "agent" and it["source"] in sources}
    sessions = read_sessions(project, days) if sessions is None else sessions
    items = []
    for h in HELPERS:
        path = folder / f"{h['name']}.md"
        if path.exists():
            action = "skip: a file with this name already exists (it is never overwritten)"
        elif h["name"] in configured:
            action = "skip: an agent with this name is already configured elsewhere"
        else:
            action = "create"
        items.append({"name": h["name"], "model": h["model"], "path": str(path), "action": action,
                      "content": _content(h)})
    return {"project": str(project), "scope": scope, "folder": str(folder), "items": items,
            "evidence": _evidence(sessions)}


def write(p):
    """Create the planned files that don't exist. Returns the paths written."""
    folder = Path(p["folder"])
    manifest_file = folder / MANIFEST
    manifest = _read_manifest(manifest_file)
    written = []
    for it in p["items"]:
        path = Path(it["path"])
        if it["action"] != "create" or path.exists():
            continue
        folder.mkdir(parents=True, exist_ok=True)
        try:
            with path.open("x", encoding="utf-8") as f:  # "x": never overwrite a file made meanwhile
                f.write(it["content"])
        except FileExistsError:
            continue
        manifest[path.name] = _hash(it["content"])
        manifest_file.write_text(json.dumps(manifest, indent=2), encoding="utf-8")  # saved after every file
        written.append(str(path))
    return written


def remove(project=".", scope="project"):
    """Delete only the helper files Thrift wrote, and only while they are unchanged."""
    folder = agents_dir(project, scope)
    manifest_file = folder / MANIFEST
    manifest = _read_manifest(manifest_file)
    removed, kept = [], []
    for name, digest in list(manifest.items()):
        if name not in HELPER_FILES:  # only Thrift's own helper files, never a path from elsewhere
            manifest.pop(name)
            continue
        path = folder / name
        if not path.exists():
            manifest.pop(name)
            continue
        if _hash(path.read_text(encoding="utf-8")) != digest:
            kept.append(str(path))  # you edited it: it's yours now
            continue
        path.unlink()
        manifest.pop(name)
        removed.append(str(path))
    if manifest:
        manifest_file.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    elif manifest_file.exists():
        manifest_file.unlink()
    return removed, kept


def _read_manifest(f):
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def undo_command(p):
    import shlex
    cmd = "thrift-router helpers --remove"
    if p["scope"] == "user":
        return cmd + " --user"
    return f"{cmd} {shlex.quote(p['project'])}"


def to_text(p, written=None):
    where = "all your projects" if p["scope"] == "user" else Path(p["project"]).name
    lines = [f"🧰 Cheaper helpers · {where}", "   Claude Code subagents that run simple work on cheaper models. "
             "Offline: no model calls.", ""]
    for it in p["items"]:
        mark = "✅" if written and it["path"] in written else ("➕" if it["action"] == "create" else "⏭️")
        lines.append(f"   {mark} {it['name']:<13} {it['model']:<7} {it['action']}")
    lines.append(f"\n   Folder: {p['folder']}")
    ev = p["evidence"]
    if ev:
        lines.append(f"   In your last {ev['sessions']} session(s): {ev['edits']} file edits, "
                     f"{ev['delegated']} hand-offs to subagents.")
        if ev["edits"] and not ev["delegated"]:
            lines.append("   Every edit ran on the main session's model. Small edits could go to quick-edit instead.")
    if written is None:
        lines += ["", "   This is a preview. Run with --write to create the files (existing files are never changed).",
                  f"   Undo later: {undo_command(p)} (it deletes only files Thrift wrote and you haven't edited)."]
    elif written:
        lines += ["", "   Next: in Claude Code, ask for example \"use quick-edit to fix the typo in README\".",
                  "   Claude Code may also pick a helper by itself when the task matches its description.",
                  "   On a subscription, helper runs share your allowance; smaller models usually use less of it "
                  "for the same work than Opus does.", f"   Undo: {undo_command(p)}"]
    else:
        lines += ["", "   Nothing was written: every helper already exists."]
    return "\n".join(lines)
