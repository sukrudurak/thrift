"""
claudemd.py - The "CLAUDE.md files" part of the audit (roadmap item 12 B).

Claude Code builds its instructions in layers: CLAUDE.md files (always loaded), their @imports
(loaded with them), .claude/rules/ (always loaded unless a rule has a `paths` field), skills
(only their name and description until used), hooks and permission rules (enforced, not just
asked for), and auto memory (MEMORY.md, loaded up to a limit). These checks find instructions
sitting in a more expensive or weaker layer than they need. Offline: reads files, changes nothing.

Each finding gives an estimated token cost per session (about 4 characters per token).
"""

import re
from pathlib import Path

from . import finding, est_tokens

MAX_LINES = 200            # Claude Code's guidance: keep each CLAUDE.md under about 200 lines
BIG_IMPORT = 1000          # tokens: an @import this large is loaded every session
MEMORY_LINES, MEMORY_BYTES = 200, 25_000   # auto memory loads at most this much of MEMORY.md
LONG_RULE, LONG_SKILL = 200, 500           # lines: on-demand files longer than this are worth cutting

ENFORCEABLE = re.compile(
    r"\b(never|don't|do not|must not)\b[^.\n]{0,60}\b(commit|push|publish|upload|delete|remove|rm|read|open|"
    r"edit|modify|run|install|force[- ]push|deploy|print|log)\b", re.I)
STOP = {"the", "a", "an", "to", "of", "in", "on", "for", "and", "or", "your", "you", "with", "it", "be", "is", "use"}


def _frontmatter(text):
    m = re.match(r"^---\s*\n(.*?)\n---", text, re.S)
    return m.group(1) if m else ""


def _numbered_runs(text, at_least=5):
    """Lengths of runs of consecutive numbered lines (1. 2. 3. ...)."""
    runs, n = [], 0
    for line in text.splitlines():
        if re.match(r"^\s*\d+[.)]\s+\S", line):
            n += 1
        else:
            if n >= at_least:
                runs.append(n)
            n = 0 if line.strip() else n
    if n >= at_least:
        runs.append(n)
    return runs


def _words(s):
    return {w for w in re.findall(r"[a-z0-9_.-]+", s.lower()) if w not in STOP and len(w) > 2}


def _contradictions(lines):
    """Pairs of 'always X' and 'never X' lines about the same thing (a heuristic)."""
    always = [(ln, _words(re.sub(r"(?i).*\balways\b", "", ln))) for ln in lines if re.search(r"(?i)\balways\b", ln)]
    never = [(ln, _words(re.sub(r"(?i).*\b(never|don't|do not)\b", "", ln))) for ln in lines
             if re.search(r"(?i)\b(never|don't|do not)\b", ln)]
    pairs = []
    for a, wa in always:
        for b, wb in never:
            if len(wa & wb) >= 3 and len(wa & wb) >= 0.6 * min(len(wa), len(wb)):
                pairs.append((a.strip(), b.strip()))
    return pairs


def check_layers(md_files, project):
    project = Path(project).resolve()
    F = []
    for f in md_files:
        name = Path(f["path"]).name
        text = f["text"]
        lines = text.splitlines()
        if name == "MEMORY.md":
            size = len(text.encode("utf-8"))
            if len(lines) > MEMORY_LINES * 0.8 or size > MEMORY_BYTES * 0.8:
                F.append(finding(
                    "Auto memory near its loading limit", f["path"],
                    f"{len(lines)} lines, {size:,} bytes; Claude Code loads only the first {MEMORY_LINES} lines "
                    f"or {MEMORY_BYTES // 1000} KB of MEMORY.md",
                    "Move detail into topic files next to MEMORY.md and keep MEMORY.md as a short index.",
                    f"~{f['tokens']:,} tokens per session now; anything past the limit isn't loaded at all",
                    25, "none", "Past the limit, newer memories are silently left out.", check=1, confidence="high"))
            continue
        if f.get("imported_by") and f["tokens"] > BIG_IMPORT:
            F.append(finding(
                "Large @import in CLAUDE.md", f["path"],
                f"~{f['tokens']:,} tokens, imported by {f['imported_by']}",
                "Import only what every session needs; mention the file by path instead so Claude reads it when "
                "relevant, or turn it into a skill.",
                f"~{f['tokens']:,} tokens per session", min(45, f["tokens"] // 80), "low",
                "An @import is loaded in full with the CLAUDE.md that imports it, every session.",
                check=1, confidence="high"))
        # the existing "Long CLAUDE.md" check already covers files over ~1500 tokens
        if name in ("CLAUDE.md", "CLAUDE.local.md") and len(lines) > MAX_LINES and f["tokens"] <= 1500:
            F.append(finding(
                "CLAUDE.md over 200 lines", f["path"], f"{len(lines)} lines (~{f['tokens']:,} tokens)",
                "Keep the always-loaded file under about 200 lines: move procedures to skills, path-specific "
                "rules to .claude/rules/ with a paths field, and reference material to files Claude reads when needed.",
                f"~{f['tokens']:,} tokens per session", min(50, len(lines) // 8), "low",
                "Long instruction files cost tokens every session and are followed less reliably.",
                check=1, confidence="high"))
        for run in _numbered_runs(text):
            F.append(finding(
                "Step-by-step procedure in an always-loaded file", f["path"],
                f"a numbered procedure of {run} steps",
                "Make it a skill (.claude/skills/NAME/SKILL.md): only its one-line description loads until it's used.",
                f"~{run * 20:,} tokens per session (estimate)", 20, "none",
                "Procedures are needed only for one task, but in CLAUDE.md they're paid for in every session.",
                check=1, confidence="medium"))
            break
        rules = [ln for ln in lines if ENFORCEABLE.search(ln)]
        if rules:
            F.append(finding(
                "\"Never do X\" rules that could be enforced", f["path"],
                f"{len(rules)} line(s), e.g. \"{rules[0].strip()[:90]}\"",
                "Turn hard limits into permission deny rules (.claude/settings.json) or a PreToolUse hook, which "
                "block the action; keep only the reason in CLAUDE.md.",
                "small tokens; mainly safety", 15, "none",
                "Instructions can be missed; deny rules and hooks are applied every time.",
                check=1, confidence="medium"))
        pairs = _contradictions(lines)
        if pairs:
            a, b = pairs[0]
            F.append(finding(
                "Possibly contradicting instructions", f["path"],
                f"\"{a[:70]}\" and \"{b[:70]}\"",
                "Keep one of them, or say when each applies.", "small tokens; fewer wrong turns", 12, "none",
                "Contradicting instructions make Claude guess, which can mean repeated work.",
                check=1, confidence="low", kind="investigate"))
    # .claude/rules without paths: always loaded
    rules_dir = project / ".claude" / "rules"
    for rule in sorted(rules_dir.rglob("*.md")) if rules_dir.is_dir() else []:
        text = rule.read_text(encoding="utf-8", errors="ignore")
        tokens = est_tokens(text)
        if not re.search(r"(?m)^paths\s*:", _frontmatter(text)):
            F.append(finding(
                "Rule file without a paths field", str(rule),
                f"~{tokens:,} tokens; no `paths` in its frontmatter, so it loads in every session",
                "Add `paths:` (for example `paths: [\"src/**/*.py\"]`) so it loads only when Claude works on "
                "matching files.", f"up to ~{tokens:,} tokens per session", min(30, 5 + tokens // 60), "none",
                "Path-scoped rules load only when relevant.", check=1, confidence="high"))
        elif len(text.splitlines()) > LONG_RULE:
            F.append(finding(
                "Long path-scoped rule", str(rule), f"{len(text.splitlines())} lines (~{tokens:,} tokens)",
                "Cut it to what matters most for those files, or split it.", f"~{tokens:,} tokens when it loads",
                10, "none", "Even on-demand files cost tokens each time they load.", check=1))
    skills = project / ".claude" / "skills"
    for skill in sorted(skills.glob("*/SKILL.md")) if skills.is_dir() else []:
        n = len(skill.read_text(encoding="utf-8", errors="ignore").splitlines())
        if n > LONG_SKILL:
            F.append(finding(
                "Long skill file", str(skill), f"{n} lines",
                "Keep SKILL.md short and move detail into files the skill points to.",
                "tokens each time the skill is used", 10, "none",
                "A skill's whole SKILL.md loads when it's used.", check=1))
    local = project / "CLAUDE.local.md"
    gitignore = project / ".gitignore"
    if local.exists() and (project / ".git").exists():
        ignored = gitignore.exists() and re.search(r"(?m)^/?CLAUDE\.local\.md\s*$",
                                                   gitignore.read_text(encoding="utf-8", errors="ignore"))
        if not ignored:
            F.append(finding(
                "CLAUDE.local.md isn't in .gitignore", str(local), "your personal instructions could be committed",
                "Add CLAUDE.local.md to .gitignore.", "none (privacy)", 20, "none",
                "CLAUDE.local.md is meant for your own notes and shouldn't be shared.", check=1, confidence="high"))
    return F
