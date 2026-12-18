"""retro.py - Thrift Retro (capability 8): learn from repeated mistakes, once.

Failures are noted automatically as observations (from Thrift Verify, the queue and the overnight loop):
the error is reduced to a fingerprint, so the same mistake is counted instead of stored again. When one
happens a second time it becomes a lesson candidate. A lesson is: what went wrong, the root cause, the fix
and one short prevention rule. You can list, edit and delete lessons.

A lesson's rule can then be proposed as one line for CLAUDE.md or AGENTS.md. It uses the Instruction
Optimiser's proposal, so you see the diff, a backup is made and you can restore it. Confirmed lessons are
also written to the project wiki (lessons.md), where retrieval finds them only when they are relevant.

Nothing secret is stored: text that looks like a key, token or password is removed or refused, and only
the error and the file names are kept, never file contents. Zero model calls. Idea from astra-retro (NOTICE).
"""

import difflib
import hashlib
import re
from pathlib import Path

from . import common

CAUSES = [("missing dependency or import", r"ModuleNotFoundError|ImportError|Cannot find module|unresolved import"),
          ("syntax error", r"SyntaxError|IndentationError|Unexpected token|parse error"),
          ("wrong file path", r"FileNotFoundError|No such file|ENOENT|cannot find the path"),
          ("behaviour does not match the test", r"AssertionError|assert |expected .* (got|but)|FAILED tests?/"),
          ("type or attribute mistake", r"TypeError|AttributeError|NameError|undefined is not|is not a function"),
          ("too slow or stuck", r"timed out|Timeout|TimeoutError"),
          ("permission or scope", r"PermissionError|EACCES|refused|not allowed|Operation not permitted"),
          ("command not found", r"command not found|is not recognized|not found on PATH|could not start")]
MAX_RULE = 200


def _file(project):
    return common.state_dir(common.project_root(project)) / "lessons.json"


def _load(project):
    return common.read_json(_file(project), {"observations": {}, "lessons": {}}) or {"observations": {}, "lessons": {}}


def _save(project, data):
    common.write_json(_file(project), data)


def normalise(text):
    """The error reduced to what stays the same between occurrences (no numbers, paths, ids or times)."""
    t = common.scrub(text or "")
    lines = [ln for ln in t.splitlines() if re.search(r"(Error|Exception|FAILED|failed|error:|assert)", ln)] or \
        t.strip().splitlines()[-3:]
    t = " ".join(lines[-3:])
    t = re.sub(r"0x[0-9a-f]+|\b[0-9a-f]{8,}\b", "<id>", t, flags=re.I)
    t = re.sub(r"(?:[A-Za-z]:)?[\\/][\w .\\/-]+", "<path>", t)
    t = re.sub(r"\d+(\.\d+)?", "<n>", t)
    return re.sub(r"\s+", " ", t).strip()[:300]


def cause_of(text):
    return next((name for name, pat in CAUSES if re.search(pat, text or "", re.I)), "unclear: read the error")


def observe(project, source, text, files=()):
    """Note a failure. Returns the observation with its count (2 or more means it is recurring)."""
    if not common.settings()["enabled"].get("retro"):
        return None
    data = _load(project)
    norm = normalise(text)
    if not norm:
        return None
    key = hashlib.sha256(norm.encode()).hexdigest()[:12]
    o = data["observations"].get(key) or {"id": key, "error": norm, "cause": cause_of(text), "count": 0,
                                          "first": common.now(), "sources": [], "files": []}
    o["count"] += 1
    o["last"] = common.now()
    o["sources"] = (o["sources"] + [source])[-5:]
    o["files"] = sorted(set(o["files"]) | {str(f) for f in files})[:10]
    data["observations"][key] = o
    _save(project, data)
    return o


def recurring(project):
    data = _load(project)
    taken = {lesson.get("from") for lesson in data["lessons"].values()}
    return [o for o in data["observations"].values() if o["count"] >= 2 and o["id"] not in taken]


def draft(project, obs_id):
    """A lesson drafted from a recurring observation (you review and edit it before it counts)."""
    o = _load(project)["observations"].get(obs_id)
    if not o:
        raise ValueError(f"No observation {obs_id}.")
    rule = {"missing dependency or import": "Check the import path and that the package is declared before "
                                            "finishing.",
            "wrong file path": "Use paths relative to the project root and check they exist before using them.",
            "behaviour does not match the test": "Run the failing test on its own before and after the fix.",
            "syntax error": "Run the project's test or build command after every edit.",
            "command not found": "Use the project's own commands; name them in the instruction file."
            }.get(o["cause"], f"Before finishing, check for: {o['error'][:80]}")
    return {"mistake": o["error"][:160], "cause": o["cause"], "fix": "", "rule": rule, "from": obs_id,
            "files": o["files"]}


def add(project, mistake, cause, fix, rule, files=(), source="user", from_obs=None):
    common.require("retro")
    for field in (mistake, cause, fix, rule):
        if common.find_secrets(field or ""):
            raise ValueError("A lesson can't hold a key, token or password. Nothing was saved.")
    rule = " ".join((rule or "").split())
    if not rule:
        raise ValueError("A lesson needs one short prevention rule.")
    if len(rule) > MAX_RULE:
        raise ValueError(f"Keep the rule to one short line (at most {MAX_RULE} characters).")
    data = _load(project)
    lid = "L-" + common.fingerprint(rule, common.now())[:8]
    data["lessons"][lid] = {"id": lid, "mistake": mistake, "cause": cause, "fix": fix, "rule": rule,
                            "files": list(files), "source": source, "from": from_obs, "added": common.now(),
                            "promoted": []}
    _save(project, data)
    common.audit(common.project_root(project), "retro", "lesson added", id=lid)
    return data["lessons"][lid]


def edit(project, lesson_id, **fields):
    data = _load(project)
    lesson = data["lessons"].get(lesson_id)
    if not lesson:
        raise ValueError(f"No lesson {lesson_id}.")
    for k, v in fields.items():
        if k in ("mistake", "cause", "fix", "rule") and v is not None:
            if common.find_secrets(v):
                raise ValueError("A lesson can't hold a key, token or password.")
            lesson[k] = " ".join(v.split()) if k == "rule" else v
    if len(lesson["rule"]) > MAX_RULE:
        raise ValueError(f"Keep the rule to at most {MAX_RULE} characters.")
    _save(project, data)
    return lesson


def delete(project, lesson_id):
    data = _load(project)
    if data["lessons"].pop(lesson_id, None) is None:
        raise ValueError(f"No lesson {lesson_id}.")
    _save(project, data)
    common.audit(common.project_root(project), "retro", "lesson deleted", id=lesson_id)


def forget_observation(project, obs_id):
    data = _load(project)
    data["observations"].pop(obs_id, None)
    _save(project, data)


def lessons(project):
    return list(_load(project)["lessons"].values())


def observations(project):
    return sorted(_load(project)["observations"].values(), key=lambda o: -o["count"])


def propose_rule(project, lesson_id, target=None):
    """One line for the instruction file, as an Instruction Optimiser proposal (diff, backup, restore)."""
    from . import instructions
    root = common.project_root(project)
    lesson = next((x for x in lessons(root) if x["id"] == lesson_id), None)
    if not lesson:
        raise ValueError(f"No lesson {lesson_id}.")
    files = instructions.find(root)
    target = Path(root) / target if target else next((f for f in files if f.name in ("CLAUDE.md", "AGENTS.md")
                                                       and f.parent == root), root / "CLAUDE.md")
    old = common.read_text(target) if target.exists() else ""
    norm = instructions._norm(lesson["rule"])
    if any(instructions._norm(ln) == norm or instructions._similar(instructions._norm(ln), norm)
           for ln in old.splitlines()):
        return {"already": True, "path": str(target)}
    new = old.rstrip("\n")
    if not re.search(r"(?m)^## Lessons\s*$", new):
        new += ("\n\n" if new else "") + "## Lessons"
    new += f"\n- {lesson['rule']}\n"
    rel = str(target.relative_to(root))
    item = {"path": rel, "abs": str(target), "sha": hashlib.sha256(old.encode()).hexdigest(),
            "before_tokens": common.tokens(old), "after_tokens": common.tokens(new), "cuts": [], "empty_headings": [],
            "contradictions": [], "new": new, "old": old}
    proposal = {"project": str(root), "files": [item], "before_tokens": item["before_tokens"],
                "after_tokens": item["after_tokens"], "saved_tokens": item["before_tokens"] - item["after_tokens"],
                "suggestions": [], "groups": [], "basis": f"one line from lesson {lesson_id}"}
    common.write_json(common.state_dir(root) / "instructions" / "proposal.json", proposal)
    return {"already": False, "path": rel, "diff": "".join(difflib.unified_diff(
        old.splitlines(True), new.splitlines(True), rel, rel + " (proposed)")), "added_tokens": common.tokens(new) - common.tokens(old)}


def promote(project, lesson_id):
    """Write a confirmed lesson to the project wiki (lessons.md)."""
    from . import wiki
    root = common.project_root(project)
    data = _load(root)
    lesson = data["lessons"].get(lesson_id)
    if not lesson:
        raise ValueError(f"No lesson {lesson_id}.")
    text = f"Rule: {lesson['rule']}\n\nWhat went wrong: {lesson['mistake']}\n\nCause: {lesson['cause']}"
    if lesson.get("fix"):
        text += f"\n\nFix: {lesson['fix']}"
    wiki.record(root, "lesson", lesson["rule"][:80], text, lesson.get("files", []))
    lesson["promoted"] = sorted(set(lesson.get("promoted", [])) | {"wiki"})
    _save(root, data)
    return lesson
