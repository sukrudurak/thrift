"""
sessions.py - Claude Code session habits for this project.

Reads the session logs Claude Code keeps in ~/.claude/projects/<project>/.
Only numbers are used (model names, token counts, message counts). The text
of your conversations is never printed or saved in the report.
"""

import json
from collections import Counter
from datetime import datetime, timedelta, timezone

from . import finding
from .scan import model_tier
from .setup import project_transcript_dirs

LONG_CONTEXT = 120_000  # tokens in the context window


def read_sessions(project, days=30):
    since = datetime.now(timezone.utc) - timedelta(days=days)
    sessions = []
    for folder in project_transcript_dirs(project):
        for f in folder.glob("*.jsonl"):
            if datetime.fromtimestamp(f.stat().st_mtime, timezone.utc) < since:
                continue
            s = {"file": f.name, "turns": 0, "max_context": 0, "compactions": 0, "models": Counter(),
                 "small_turns_top_model": 0, "tokens": Counter()}
            for raw in f.read_text(encoding="utf-8", errors="ignore").splitlines():
                try:
                    row = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if row.get("isCompactSummary") or row.get("subtype") == "compact_boundary":
                    s["compactions"] += 1
                message = row.get("message") if isinstance(row.get("message"), dict) else {}
                usage = message.get("usage")
                if row.get("type") != "assistant" or not usage:
                    continue
                model = message.get("model", "?")
                if model.startswith("<"):
                    continue
                s["turns"] += 1
                s["models"][model] += 1
                context = sum(int(usage.get(k) or 0) for k in
                              ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
                s["max_context"] = max(s["max_context"], context)
                s["tokens"][model] += context + int(usage.get("output_tokens") or 0)
                if model_tier(model) == "top" and int(usage.get("output_tokens") or 0) < 300:
                    s["small_turns_top_model"] += 1
            if s["turns"]:
                sessions.append(s)
    return sessions


def check_sessions(sessions):
    """Findings and the answer for check 11 (session habits)."""
    if not sessions:
        return [], ("can't tell", "No Claude Code session logs found for this project in the last 30 days."), {}
    F = []
    long_ones = [s for s in sessions if s["max_context"] > LONG_CONTEXT and s["compactions"] == 0]
    turns = sum(s["turns"] for s in sessions)
    top_turns = sum(c for s in sessions for m, c in s["models"].items() if model_tier(m) == "top")
    small_top = sum(s["small_turns_top_model"] for s in sessions)
    tokens = Counter()
    for s in sessions:
        tokens.update(s["tokens"])

    if long_ones:
        F.append(finding("Very long sessions that are never cleared or compacted", f"{len(long_ones)} session(s)",
                         f"context reached up to {max(s['max_context'] for s in long_ones):,} tokens with no compaction",
                         "Use /clear between unrelated tasks and /compact in long tasks.",
                         "every later message re-sends the whole long context", 65, "none",
                         "Each message in a session carries all earlier messages, so a long chat makes every turn expensive.",
                         check=11))
    if turns and small_top / turns > 0.3:
        F.append(finding("Largest model used for small edits", f"{small_top} of {turns} turns",
                         f"{small_top / turns:.0%} of turns were on a top model and produced under 300 tokens",
                         "Use /model sonnet for routine edits and switch up only for hard problems.",
                         "about 50% on those turns", 45, "low",
                         "Small edits rarely need the most expensive model.", check=11))
    summary = (f"{len(sessions)} session(s), {turns} assistant turns in 30 days; "
               f"{top_turns / turns:.0%} on top models; {len(long_ones)} long session(s) without compaction.")
    return F, ("found" if F else "not found", summary), dict(tokens.most_common())
