"""
memory.py - conversation memory that stays cheap.

A session keeps the most recent messages word for word. When the chat gets
long, Haiku (the cheapest model) summarises the older messages into a short
summary. So follow-ups like "make it shorter" work without sending the whole
chat to an expensive model every time.

Index plus topic files: each saved conversation is its own file (sessions/NAME.json, as before),
and sessions/index.json with index.md keeps one short line per conversation. A request in a
session gets its own summary, the short index of the others, and the summary of at most one
other conversation that clearly matches the request (Thrift's own keyword search). Older
session files keep working: the index is built from them the first time it's needed.
"""

import json
import re
import time

from . import paths


def _safe(name):
    return re.sub(r"[^A-Za-z0-9_-]", "_", name)[:60] or "default"


class Session:
    def __init__(self, name):
        self.name = name
        self.file = paths.data_dir() / "sessions" / f"{_safe(name)}.json"
        self.summary, self.messages, self.last_task_type, self.related = "", [], None, None
        if self.file.exists():
            data = json.loads(self.file.read_text(encoding="utf-8"))
            self.summary = data.get("summary", "")
            self.messages = data.get("messages", [])
            self.last_task_type = data.get("last_task_type")

    @property
    def is_empty(self):
        return not self.summary and not self.messages

    def system_note(self, request=None, settings=None):
        """Extra text for the system prompt: this conversation's summary, the short index of the
        others, and the summary of one other conversation that clearly matches the request."""
        settings = settings or {}
        note = f"\n\nSummary of the earlier conversation:\n{self.summary}" if self.summary else ""
        lines = int(settings.get("index_lines", 15))
        if not lines:
            return note
        others = [e for e in load_index() if e["name"] != self.name][:lines]
        if others:
            note += ("\n\nOther saved conversations (one line each; ask the user before relying on them):\n"
                     + "\n".join(f"- {e['name']}: {e['title']}" for e in others))
        related = related_session(request, exclude=self.name) if request and settings.get("related", True) else None
        if related:
            note += f"\n\nSummary of the related conversation '{related.name}':\n{related.summary[:3000]}"
            self.related = related.name
        return note

    def history(self):
        return [dict(m) for m in self.messages]

    def add(self, user_text, answer, task_type):
        self.messages += [{"role": "user", "content": user_text},
                          {"role": "assistant", "content": answer}]
        self.last_task_type = task_type

    def needs_summary(self, settings):
        size = len(self.summary) + sum(len(m["content"]) for m in self.messages)
        return size > settings["summarise_after_chars"] and len(self.messages) > settings["keep_recent_messages"]

    def compress(self, summarise, settings):
        """Summarise the older messages with the given function (text -> summary)."""
        keep = settings["keep_recent_messages"]
        keep += keep % 2  # keep whole question-and-answer pairs
        old, self.messages = self.messages[:-keep], self.messages[-keep:]
        transcript = "\n\n".join(f"{m['role'].upper()}: {m['content'][:4000]}" for m in old)
        self.summary = summarise(self.summary, transcript)

    def save(self):
        self.file.parent.mkdir(parents=True, exist_ok=True)
        paths.atomic_write_text(self.file, json.dumps({"summary": self.summary, "messages": self.messages,
                                                       "last_task_type": self.last_task_type}, indent=2))
        update_index(self)

    def clear(self):
        self.summary, self.messages, self.last_task_type = "", [], None
        if self.file.exists():
            self.file.unlink()
        update_index(self, remove=True)


def _title(session):
    first = next((m["content"] for m in session.messages if m["role"] == "user"), "") or session.summary
    return re.sub(r"\s+", " ", first).strip()[:80] or "(empty)"


def _index_files():
    folder = paths.data_dir() / "sessions"
    return folder / "index.json", folder / "index.md"


def load_index():
    """One entry per saved conversation, newest first. Built from the session files if missing."""
    f, _ = _index_files()
    try:
        entries = json.loads(paths.read_text_shared(f))
        if {e["name"] for e in entries} == set(list_sessions()):
            return entries
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return rebuild_index()


def rebuild_index():
    entries = [_entry(Session(n), (paths.data_dir() / "sessions" / f"{n}.json").stat().st_mtime)
               for n in list_sessions()]
    _write_index(entries)
    return sorted(entries, key=lambda e: -e["updated"])


def _entry(s, updated=None):
    return {"name": s.name, "title": _title(s), "updated": updated or time.time(), "messages": len(s.messages),
            "summary_chars": len(s.summary)}


def update_index(session, remove=False):
    entries = [e for e in load_index() if e["name"] != session.name]
    if not remove:
        entries.append(_entry(session))
    _write_index(entries)


def _write_index(entries):
    entries = sorted(entries, key=lambda e: -e["updated"])
    f, md = _index_files()
    f.parent.mkdir(parents=True, exist_ok=True)
    paths.atomic_write_text(f, json.dumps(entries, indent=2))
    lines = ["# Saved conversations", "", "One line per conversation, newest first. Each has its own file here.", ""]
    lines += [f"- **{e['name']}** ({time.strftime('%Y-%m-%d', time.localtime(e['updated']))}, "
              f"{e['messages']} messages): {e['title']}" for e in entries]
    paths.atomic_write_text(md, "\n".join(lines) + "\n")


def related_session(request, exclude=None):
    """The one other conversation that clearly matches the request (most of its words), or None."""
    from .longctx import rank
    from .playbook import _tokens
    parts = []
    for e in load_index():
        if e["name"] == exclude:
            continue
        s = Session(e["name"])
        if s.summary:
            parts.append((e["name"], e["title"] + " " + s.summary))
    q = set(_tokens(request or ""))
    if not parts or len(q) < 2:
        return None
    best = rank(request, parts, k=1)
    if not best:
        return None
    name, text = best[0]
    overlap = q & set(_tokens(text))
    return Session(name) if len(overlap) >= 2 and len(overlap) >= 0.4 * len(q) else None


def list_sessions():
    folder = paths.data_dir() / "sessions"
    return sorted(f.stem for f in folder.glob("*.json") if f.name != "index.json") if folder.exists() else []
