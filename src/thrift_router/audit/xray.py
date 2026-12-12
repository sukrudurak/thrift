"""
xray.py - Usage X-ray: "What happened in this session and what could I change next time?"

Reads the Claude Code session logs on this computer (~/.claude/projects/...) and Thrift's own
ledger. Zero model calls. It keeps only what it needs to count: tool names, file paths, short
fingerprints of error messages and read results, and the size of tool output. Conversation text,
error text and file contents are not saved.

Every finding has three parts:
  observation  what the records show, in plain numbers ("this file was read 6 times")
  action       one practical change for next time
  uncertainty  what the records cannot show

It never turns an observation into a share of your allowance: a file read or a long session
does not say what percentage of your usage one task took.
"""

import hashlib
import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .setup import project_transcript_dirs

READ_TOOLS = {"Read"}
REPEATED_READS = 3          # an unchanged file read this many times in one session is reported
REPEATED_ERRORS = 3         # the same error this many times in one session is reported
LARGE_OUTPUT_CHARS = 20000  # a single tool output this big went into the model's context


def _time(row):
    try:
        return datetime.fromisoformat(str(row.get("timestamp", "")).replace("Z", "+00:00"))
    except ValueError:
        return None


def _text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


def _fingerprint(text):
    """A short, stable id for an error message (the first line, without numbers that change).
    Only the id is kept: error text can hold private data."""
    first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")[:300]
    norm = "".join("#" if ch.isdigit() else ch for ch in first)
    return hashlib.sha1(norm.encode("utf-8", "ignore")).hexdigest()[:10]


def _content_id(text):
    return hashlib.sha1(text.encode("utf-8", "ignore")).hexdigest()[:16]


def read_session(path, since=None):
    """One session file -> counts only. Text of the conversation is not kept.
    since: only entries at or after this time are counted (a resumed old session keeps its old entries)."""
    s = {"file": Path(path).name, "start": None, "end": None, "tools": Counter(), "reads": defaultdict(int),
         "unchanged_reads": defaultdict(int), "errors": Counter(), "large_outputs": [],
         "tool_names": {}, "mcp_servers": Counter(), "skills": Counter(), "agents": Counter(), "commands": Counter()}
    pending_reads = {}  # tool_use id -> (file, part) until its result arrives
    last_result = {}    # (file, part) -> fingerprint of the last successful read result
    for raw in Path(path).read_text(encoding="utf-8", errors="ignore").splitlines():
        try:
            row = json.loads(raw)
        except json.JSONDecodeError:
            continue
        when = _time(row)
        if since and when and when < since:
            continue
        if when:
            s["start"] = min(s["start"], when) if s["start"] else when
            s["end"] = max(s["end"], when) if s["end"] else when
        message = row.get("message") if isinstance(row.get("message"), dict) else {}
        if row.get("type") == "user" and isinstance(message.get("content"), str) and "<command-name>" in message["content"]:
            # a slash command the person typed: keep only its name
            cmd = message["content"].split("<command-name>", 1)[1].split("</command-name>", 1)[0].strip().lstrip("/")
            if cmd:
                s["commands"][cmd] += 1
        content = message.get("content") if isinstance(message.get("content"), list) else []
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                name = block.get("name", "?")
                s["tools"][name] += 1
                s["tool_names"][block.get("id")] = name
                args = block.get("input") or {}
                if name.startswith("mcp__") and name.count("__") >= 2:
                    s["mcp_servers"][name.split("__")[1]] += 1
                elif name == "Skill" and args.get("skill"):
                    s["skills"][str(args["skill"]).lstrip("/")] += 1  # plugin skills keep their namespace
                elif name in ("Task", "Agent") and args.get("subagent_type"):
                    s["agents"][str(args["subagent_type"])] += 1
                target = args.get("file_path") or args.get("notebook_path")
                if name in READ_TOOLS and target:  # counted when its result shows it succeeded
                    pending_reads[block.get("id")] = (target, (args.get("offset"), args.get("limit")))
            elif block.get("type") == "tool_result":
                text = _text(block.get("content"))
                tool = s["tool_names"].get(block.get("tool_use_id"), "?")
                read = pending_reads.pop(block.get("tool_use_id"), None)
                if block.get("is_error"):
                    key = (tool, _fingerprint(text))  # grouped per tool
                    s["errors"][key] += 1
                elif read:
                    target, part = read
                    s["reads"][target] += 1
                    cid = _content_id(text)
                    # "unchanged" only when the same part came back with exactly the same text
                    if last_result.get((target, part)) == cid:
                        s["unchanged_reads"][target] += 1
                    last_result[(target, part)] = cid
                if len(text) >= LARGE_OUTPUT_CHARS:
                    s["large_outputs"].append((tool, len(text)))
    return s


def read_sessions(project, days=7):
    since = datetime.now(timezone.utc) - timedelta(days=days)
    out = []
    for folder in project_transcript_dirs(project):
        for f in sorted(folder.glob("*.jsonl")):
            if datetime.fromtimestamp(f.stat().st_mtime, timezone.utc) < since:
                continue  # not touched since: nothing in it is recent
            s = read_session(f, since)  # entries are filtered by their own time
            if s["tools"] or s["errors"] or s["commands"]:
                out.append(s)
    return out


def thrift_calls_during(sessions, ledger_rows):
    """Thrift's own optional calls (benchmarks, comparisons, batches) made while a session was open."""
    optional = [r for r in ledger_rows if r.get("kind") == "call" and
                (r.get("context") in ("benchmark", "compare") or r.get("role") in ("benchmark", "judge", "batch"))]
    hits = []
    for s in sessions:
        if not (s["start"] and s["end"]):
            continue
        n = 0
        for r in optional:
            try:
                t = datetime.fromisoformat(str(r.get("time", "")).replace("Z", "+00:00"))
            except ValueError:
                continue
            if t.tzinfo is None:
                t = t.replace(tzinfo=timezone.utc)
            if s["start"] <= t <= s["end"]:
                n += 1
        if n:
            hits.append((s, n))
    return hits


def xray(sessions, ledger_rows=(), readings=None):
    """Findings, each with an observation, one action and the uncertainty. Zero model calls."""
    F = []

    def add(kind, observation, action, uncertainty, session, weight):
        F.append({"kind": kind, "observation": observation, "action": action, "uncertainty": uncertainty,
                  "session": session, "weight": weight})

    for s in sessions:
        sid = s["file"][:8]
        for path, extra in sorted(s["unchanged_reads"].items(), key=lambda kv: -kv[1]):
            total = s["reads"][path]
            if total >= REPEATED_READS and extra >= REPEATED_READS - 1:
                add("repeated_read",
                    f"{Path(path).name} was read {total} times in session {sid}, and {extra} of those reads came "
                    "returned exactly the same text as the read before.",
                    "Ask Claude to read only the section you need, or keep the key part in your message.",
                    "Each read puts the file's text into the context. Only reads that succeeded are counted. The "
                    "log does not show whether you needed the text again.", sid, total)
        for key, count in s["errors"].most_common():
            if count >= REPEATED_ERRORS:
                tool, fid = key
                add("repeated_error",
                    f"The same {tool} error (fingerprint {fid}) appeared {count} times in session {sid}.",
                    "Stop and look at that error yourself before asking for another repair attempt.",
                    "Similar error messages are grouped by their first line; two different causes can share one.",
                    sid, count * 2)
        for tool, size in sorted(s["large_outputs"], key=lambda x: -x[1])[:3]:
            add("large_output",
                f"One {tool} result in session {sid} was {size:,} characters (about {size // 4:,} tokens). "
                "Tool results are sent to the model.",
                "Limit the output next time, for example with head, a filter or a narrower search.",
                "Characters to tokens is an estimate (about 4 characters per token).", sid, max(1, size // 5000))
    for s, n in thrift_calls_during(sessions, ledger_rows):
        add("overlap",
            f"Thrift made {n} optional call(s) (benchmarks, comparisons or batches) while session "
            f"{s['file'][:8]} was open.",
            "Run optional benchmarks when you're not coding, or set an allowance limit: "
            "thrift-router allowance keep --five-hour 25",
            "On an API key these calls are billed to the key, not to your subscription allowance.",
            s["file"][:8], n)
    if readings:
        account = []
        for window, r in readings.items():
            if isinstance(r, dict) and r.get("used_percentage") is not None:
                account.append(f"{'five-hour' if window == 'five_hour' else 'weekly'} window "
                               f"{r['used_percentage']:.0f}% used"
                               + (" (SIMULATED, not your real usage)" if r.get("source") == "simulated" else ""))
        if account:
            add("account",
                "Latest account reading: " + ", ".join(account) + ".",
                "Compare this with the findings above, but don't read them as shares of it.",
                "Account readings cover every Claude surface (chat, desktop, phone, other terminals). A drop in "
                "remaining allowance does not show which task used it.", "-", 0)
    F.sort(key=lambda f: -f["weight"])
    return F


def summary(sessions):
    tools = Counter()
    for s in sessions:
        tools.update(s["tools"])
    reads = sum(sum(s["reads"].values()) for s in sessions)
    errors = sum(sum(s["errors"].values()) for s in sessions)
    return {"sessions": len(sessions), "tool_calls": sum(tools.values()), "file_reads": reads, "errors": errors,
            "top_tools": tools.most_common(5)}


def to_text(project, sessions, findings, days):
    sm = summary(sessions)
    lines = [f"🩻 Usage X-ray · {project} · last {days} day(s)",
             f"   {sm['sessions']} session(s) · {sm['tool_calls']} tool calls · {sm['file_reads']} file reads · "
             f"{sm['errors']} tool errors · model calls made by this report: 0", ""]
    if not sessions:
        lines.append("No Claude Code session logs found for this folder in that time. Nothing to report.")
        return "\n".join(lines)
    if not findings:
        lines.append("✅ Nothing stood out: no repeated unchanged reads, repeated errors or very large outputs.")
    for i, f in enumerate(findings, 1):
        lines += [f"{i}. {f['observation']}", f"   👉 {f['action']}", f"   ❔ {f['uncertainty']}", ""]
    lines.append("This report reads counts only (tool names, file paths, error fingerprints, output sizes). "
                 "It does not save your conversation text.")
    return "\n".join(lines)
