"""
memory.py - conversation memory that stays cheap.

A session keeps the most recent messages word for word. When the chat gets
long, Haiku (the cheapest model) summarises the older messages into a short
summary. So follow-ups like "make it shorter" work without sending the whole
chat to an expensive model every time.
"""

import json
import re

from . import paths


def _safe(name):
    return re.sub(r"[^A-Za-z0-9_-]", "_", name)[:60] or "default"


class Session:
    def __init__(self, name):
        self.name = name
        self.file = paths.data_dir() / "sessions" / f"{_safe(name)}.json"
        self.summary, self.messages, self.last_task_type = "", [], None
        if self.file.exists():
            data = json.loads(self.file.read_text(encoding="utf-8"))
            self.summary = data.get("summary", "")
            self.messages = data.get("messages", [])
            self.last_task_type = data.get("last_task_type")

    @property
    def is_empty(self):
        return not self.summary and not self.messages

    def system_note(self):
        """Extra text for the system prompt, with the summary of older messages."""
        return f"\n\nSummary of the earlier conversation:\n{self.summary}" if self.summary else ""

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
        self.file.write_text(json.dumps({"summary": self.summary, "messages": self.messages,
                                         "last_task_type": self.last_task_type}, indent=2), encoding="utf-8")

    def clear(self):
        self.summary, self.messages, self.last_task_type = "", [], None
        if self.file.exists():
            self.file.unlink()


def list_sessions():
    folder = paths.data_dir() / "sessions"
    return sorted(f.stem for f in folder.glob("*.json")) if folder.exists() else []
