"""instructions.py - Thrift Instruction Optimiser (capability 1).

Tightens the instruction files an AI reads on every request: CLAUDE.md, CLAUDE.local.md, AGENTS.md,
AGENTS.override.md and .claude/rules/*.md. It builds on the audit's CLAUDE.md checks (audit/claudemd.py)
and goes one step further: it writes a proposed version, shows the diff and the estimated tokens saved,
and changes a file only when you apply it, after a backup you can restore.

What it cuts (each a group you can leave out):
  duplicate   a line that repeats an earlier line, in the same file or a file loaded with it
  generic     advice any model already follows ("write clean code", "be careful", "think step by step")
  nag         rules written for older models: generic "always run the tests" with no command, "stop for
              review after the first step", "read the whole repository before every edit"
  empty       headings left with nothing under them

What it never cuts: lines with a command or a path in backticks, do-not and never rules, security rules,
and lines that say what done means. Contradictions are reported for you to settle, never cut.
Zero model calls. Idea from astra-tune-instructions (MIT, see NOTICE).
"""

import difflib
import hashlib
import json
import re
from pathlib import Path

from .. import paths
from ..audit import claudemd
from . import common

NAMES = ("CLAUDE.md", "CLAUDE.local.md", "AGENTS.md", "AGENTS.override.md")
GROUPS = ("duplicate", "generic", "nag", "empty")

GENERIC = re.compile(
    r"^\W*(always |please |make sure (to |you )?|try to |remember to )?("
    r"write (clean|good|high[- ]quality|readable|maintainable) code|be careful|be thorough|follow best practices"
    r"|use best practices|think step by step|take your time|you are an? (expert|senior|world[- ]class)"
    r"|do your best|double[- ]check your work|be (concise|clear|helpful)|write clear (code|comments)"
    r"|keep (the )?code clean|avoid bugs|don't make mistakes|produce high[- ]quality)\b[^`]*$", re.I)
NAG = re.compile(
    r"(^\W*(always )?(remember to |make sure (to |you )?)?run (all )?(the )?tests\W*$"
    r"|stop (and ask |for (a )?review )?after (the|each|every) (first )?(step|implementation|change)"
    r"|read (the )?(whole|entire|full) (repo|repository|codebase|project) before (every|each|any)"
    r"|ask (me |the user )?before (each|every) (step|change|edit))", re.I)
PROTECT = re.compile(
    r"(`[^`]+`|\b(never|don't|do not|must not|must|forbidden|only)\b|\b(secret|key|token|password|credential|"
    r"licen[cs]e|security|privacy|gdpr)\b|\bdone (means|when)\b|https?://|\b[\w./-]+\.(py|js|ts|md|json|toml|yml|"
    r"yaml|sh|cs|php|html|css)\b|\$\w+|@[\w./-]+)", re.I)
HEADING = re.compile(r"^(#{1,6})\s+\S")


def find(project, include_global=False):
    root = Path(project)
    out = []
    for rel in common.project_files(root, {".md"}):
        p = Path(rel)
        if p.name in NAMES or (len(p.parts) >= 3 and p.parts[0] == ".claude" and p.parts[1] == "rules"):
            out.append(root / rel)
    for name in NAMES:  # untracked, ignored files such as CLAUDE.local.md are still loaded
        if (root / name).exists() and root / name not in out:
            out.append(root / name)
    for f in list(out):  # @imports are loaded with the file that names them
        for m in re.finditer(r"(?m)^\s*@([\w./-]+\.md)\s*$", common.read_text(f)):
            imp = (f.parent / m.group(1)).resolve()
            if imp.is_file() and imp.is_relative_to(root.resolve()) and imp not in out:
                out.append(imp)
    if include_global:
        for g in (Path.home() / ".claude" / "CLAUDE.md", Path.home() / ".codex" / "AGENTS.md"):
            if g.exists():
                out.append(g)
    return sorted(set(out), key=lambda p: (len(p.parts), str(p)))


def _norm(line):
    return " ".join(re.findall(r"[a-z0-9]+", line.lower()))


def _similar(a, b):
    wa, wb = set(a.split()), set(b.split())
    return len(wa) >= 5 and len(wb) >= 5 and len(wa & wb) / len(wa | wb) >= 0.85


def _is_content(line):
    s = line.strip()
    return bool(s) and not HEADING.match(s) and not s.startswith("```") and s not in ("---",)


def analyse_text(text, seen=None, groups=GROUPS):
    """Lines to cut, with the reason. `seen` holds normalised lines from files loaded before this one."""
    seen = seen if seen is not None else []
    lines = text.splitlines()
    cut, in_code, front = {}, False, text.startswith("---")
    for i, line in enumerate(lines):
        s = line.strip()
        if front:
            if i > 0 and s == "---":
                front = False
            continue
        if s.startswith("```"):
            in_code = not in_code
            continue
        if in_code or not _is_content(line):
            continue
        n = _norm(s)
        if not n:
            continue
        protected = bool(PROTECT.search(s))
        dup = next((x for x in seen if x["norm"] == n or _similar(x["norm"], n)), None)
        if dup and "duplicate" in groups:
            cut[i] = ("duplicate", f"repeats {dup['where']}")
        elif not protected and "generic" in groups and GENERIC.search(s):
            cut[i] = ("generic", "general advice the model already follows")
        elif "nag" in groups and NAG.search(s) and "`" not in s:
            cut[i] = ("nag", "a rule written for older models; name the exact check in 'Done means' instead")
        else:
            seen.append({"norm": n, "where": f"line {i + 1}"})
    keep = [ln for i, ln in enumerate(lines) if i not in cut]
    if "empty" in groups:
        keep, empty = _drop_empty_headings(keep)
    else:
        empty = []
    new = re.sub(r"\n{3,}", "\n\n", "\n".join(keep)).rstrip() + ("\n" if text.endswith("\n") else "")
    return new, cut, empty


def _drop_empty_headings(lines):
    out, dropped = [], []
    for i, line in enumerate(lines):
        m = HEADING.match(line.strip())
        if m:
            level = len(m.group(1))
            j, has = i + 1, False
            while j < len(lines):
                n = HEADING.match(lines[j].strip())
                if n and len(n.group(1)) <= level:
                    break
                if lines[j].strip():
                    has = True
                    break
                j += 1
            if not has and level > 1:
                dropped.append(line.strip())
                continue
        out.append(line)
    return out, dropped


def missing(texts):
    """What the files lack, as suggestions (never added automatically)."""
    joined = "\n".join(texts)
    tips = []
    if not re.search(r"(?i)(done (means|when)|definition of done|verify|proof command)", joined):
        tips.append("Say what done means and name the command that proves it (for example: Done means "
                    "`python -m pytest -q` passes).")
    if not re.search(r"(?i)\b(never|do not|don't|must not)\b", joined):
        tips.append("Add scope limits: files, folders and actions the AI must not touch.")
    if not re.search(r"(?i)(blocked|blocker|if stuck|change (your|the) approach)", joined):
        tips.append("Add a blocker rule: change the approach within scope and continue; ask only before "
                    "delivering a different result.")
    if not re.search(r"(?i)(pytest|npm (run )?test|cargo test|go test|make test|test command|how to (run|test))",
                     joined):
        tips.append("Name the exact test or build command.")
    return tips


def plan(project, include_global=False, groups=GROUPS):
    """The proposal for every instruction file. Writes nothing to your project."""
    root = common.project_root(project)
    files = find(root, include_global)
    seen, items, texts = [], [], []
    for f in files:
        text = common.read_text(f)
        texts.append(text)
        rel = str(f.relative_to(root)) if f.is_relative_to(root) else str(f)
        start = len(seen)
        new, cut, empty = analyse_text(text, seen, groups)
        for x in seen[start:]:
            x["where"] = f"{rel} {x['where']}"
        contradictions = claudemd._contradictions(text.splitlines())
        items.append({"path": rel, "abs": str(f), "sha": hashlib.sha256(text.encode()).hexdigest(),
                      "before_tokens": common.tokens(text), "after_tokens": common.tokens(new),
                      "cuts": [{"line": i + 1, "group": g, "why": why, "text": text.splitlines()[i].strip()[:160]}
                               for i, (g, why) in sorted(cut.items())],
                      "empty_headings": empty, "contradictions": [list(p) for p in contradictions],
                      "new": new, "old": text})
    before = sum(i["before_tokens"] for i in items)
    after = sum(i["after_tokens"] for i in items)
    result = {"project": str(root), "files": items, "before_tokens": before, "after_tokens": after,
              "saved_tokens": before - after, "suggestions": missing(texts), "groups": list(groups),
              "basis": "estimate: about four characters per token, loaded with every request"}
    proposal = common.state_dir(root) / "instructions" / "proposal.json"
    common.write_json(proposal, result)
    common.audit(root, "instructions", "proposed", files=len(items), saved_tokens=before - after)
    return result


def diff(item):
    return "".join(difflib.unified_diff(item["old"].splitlines(True), item["new"].splitlines(True),
                                        fromfile=item["path"], tofile=item["path"] + " (proposed)"))


def apply(project, only=None):
    """Replace files with the saved proposal, after a backup. A file changed since the proposal is skipped."""
    root = common.project_root(project)
    proposal = common.read_json(common.state_dir(root) / "instructions" / "proposal.json")
    if not proposal:
        raise ValueError("No proposal yet. Run: thrift-router work instructions")
    stamp = common.now().replace(":", "").replace("-", "")[:15]
    backup = common.state_dir(root) / "instructions" / "backups" / stamp
    done, skipped = [], []
    for item in proposal["files"]:
        if only and item["path"] not in only:
            continue
        if item["new"] == item["old"]:
            continue
        f = Path(item["abs"])
        current = common.read_text(f) if f.exists() else None
        if current is None or hashlib.sha256(current.encode()).hexdigest() != item["sha"]:
            skipped.append(f"{item['path']}: changed since the proposal (run the optimiser again)")
            continue
        target = backup / item["path"].replace(":", "_").lstrip("/\\")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(current, encoding="utf-8")
        paths.atomic_write_text(f, item["new"])
        done.append({"path": item["path"], "abs": item["abs"],
                     "sha_after": hashlib.sha256(item["new"].encode()).hexdigest()})
    if done:
        common.write_json(backup / "manifest.json", {"at": common.now(), "files": done})
    common.audit(root, "instructions", "applied", files=[d["path"] for d in done], backup=stamp)
    return {"backup": stamp if done else None, "applied": [d["path"] for d in done], "skipped": skipped}


def backups(project):
    d = common.state_dir(common.project_root(project)) / "instructions" / "backups"
    return sorted((p.name for p in d.iterdir() if (p / "manifest.json").exists()), reverse=True) if d.exists() else []


def restore(project, stamp=None, force=False):
    """Put the backed-up files back. A file you edited after the optimiser is kept unless force is set."""
    root = common.project_root(project)
    stamp = stamp or (backups(root) or [None])[0]
    if not stamp:
        raise ValueError("There is no backup to restore.")
    backup = common.state_dir(root) / "instructions" / "backups" / stamp
    manifest = common.read_json(backup / "manifest.json")
    if not manifest:
        raise ValueError(f"Backup {stamp} not found.")
    restored, kept = [], []
    for item in manifest["files"]:
        f = Path(item["abs"])
        now = common.read_text(f) if f.exists() else ""
        if hashlib.sha256(now.encode()).hexdigest() != item["sha_after"] and not force:
            kept.append(f"{item['path']}: edited after the optimiser, so it was left as it is (use --force)")
            continue
        old = (backup / item["path"].replace(":", "_").lstrip("/\\")).read_text(encoding="utf-8")
        paths.atomic_write_text(f, old)
        restored.append(item["path"])
    common.audit(root, "instructions", "restored", backup=stamp, files=restored)
    return {"backup": stamp, "restored": restored, "kept": kept}


def to_text(result, show_diff=True):
    lines = [f"📝 Instruction files: {len(result['files'])}  ·  about {result['before_tokens']:,} tokens now, "
             f"{result['after_tokens']:,} proposed (saves about {result['saved_tokens']:,} per request, an estimate)"]
    for item in result["files"]:
        lines.append(f"\n  {item['path']}: {item['before_tokens']:,} → {item['after_tokens']:,} tokens, "
                     f"{len(item['cuts'])} line(s) to cut")
        for c in item["cuts"][:12]:
            lines.append(f"    - line {c['line']} [{c['group']}] {c['text'][:90]}  ({c['why']})")
        for h in item["empty_headings"]:
            lines.append(f"    - empty heading: {h}")
        for a, b in item["contradictions"]:
            lines.append(f"    ⚠️  these disagree (settle it yourself): '{a[:70]}' vs '{b[:70]}'")
        if show_diff and item["new"] != item["old"]:
            lines.append(diff(item))
    if result["suggestions"]:
        lines.append("\n  Missing (add in your own words):")
        lines += [f"    - {s}" for s in result["suggestions"]]
    if any(i["new"] != i["old"] for i in result["files"]):
        lines.append("\n  Nothing has been changed. Apply with: thrift-router work instructions --apply "
                     "(a backup is made first; undo with --restore).")
    return "\n".join(lines)
