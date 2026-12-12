"""
memory.py - conversation memory that stays cheap, private and safe to share between processes.

A session keeps the most recent messages word for word. When the chat gets long, Haiku (the
cheapest model) summarises the older messages into a short summary, so follow-ups like "make it
shorter" work without sending the whole chat to an expensive model every time.

Storage:
  sessions/s-<id>.json      one file per conversation. The id is a hash of the exact name, so
                            "a/b", "a_b" and "index" are three different conversations. The
                            readable name is stored inside the file.
  memory-index/index.json   one short line per conversation (metadata lives apart from the
  memory-index/index.md     conversations, so no conversation name can clash with it)

Privacy: a request only ever gets its own conversation by default. Other conversations' titles
and summaries are added only when you turn sharing on ("share_across_sessions"), and then only
from the same project unless you also turn on "share_across_projects".

Safety between processes: saving a conversation happens under a lock, with a revision number.
If another process saved the same conversation since this one read it, the new messages are
added to what is on disk instead of overwriting it.

Older files: sessions/NAME.json from earlier versions had no project, so Thrift never gives one to a
project by itself. `thrift-router memory legacy` lists them and `thrift-router memory adopt NAME`
brings one into the current project (the old file is renamed, never deleted).
"""

import hashlib
import json
import re
import time
from pathlib import Path

from . import paths

CHUNK_CHARS = 12000          # older messages are summarised in chunks this size, never cut short
KEYWORDS = 60                # words kept per conversation in the index for the related search


def session_id(name, project=None):
    """A stable, collision-resistant id for a conversation: its project and its name together, so two
    projects that both use a conversation called "default" never share a file."""
    key = _project(project) + "\0" + str(name)
    return "s-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]


def _legacy_safe(name):
    return re.sub(r"[^A-Za-z0-9_-]", "_", name)[:60] or "default"


def _folder():
    return paths.data_dir() / "sessions"


def _index_folder():
    return paths.data_dir() / "memory-index"


def _project(project=None):
    """The canonical project folder: resolved, and case-folded where the file system ignores case."""
    import os
    try:
        path = str(Path(project or Path.cwd()).resolve())
    except OSError:
        path = str(project or "")
    return os.path.normcase(path)



def provider_of(name):
    """Which provider a saved chat belongs to: Thrift names GPT chats "openai-..." and "codex-..."."""
    return "openai" if str(name).startswith(("openai-", "codex-")) else "anthropic"


class Session:
    def __init__(self, name, project=None):
        self.name = str(name)
        self.project = _project(project)
        self.id = session_id(self.name, self.project)
        self.file = _folder() / f"{self.id}.json"
        self.summary, self.messages, self.last_task_type, self.related = "", [], None, None
        self.revision = 0
        self._new = []          # messages added since this copy was read (for a safe merge)
        self._compressed = False
        # an older conversation of this name is never opened automatically: earlier versions had no
        # projects, so it could belong to any of them. adopt() brings it in when you say so.
        self.legacy = None if self.file.exists() else self._legacy_file()
        if self.file.exists():
            data = json.loads(paths.read_text_shared(self.file))
            if data.get("project") == self.project and data.get("name") == self.name:  # its owner only
                self._load(data)

    def _load(self, data):
        self.summary = data.get("summary", "")
        self.messages = data.get("messages", [])
        self.last_task_type = data.get("last_task_type")
        self.revision = int(data.get("revision", 0))

    def _legacy_file(self):
        """sessions/NAME.json from an earlier version, if one with this name is waiting to be adopted."""
        old = _folder() / f"{_legacy_safe(self.name)}.json"
        if old.name == "index.json" or not old.exists():
            return None
        try:
            return old if _is_conversation(json.loads(paths.read_text_shared(old))) else None
        except (OSError, ValueError):
            return None

    @property
    def is_empty(self):
        return not self.summary and not self.messages

    def system_note(self, request=None, settings=None):
        """Extra text for the system prompt. Always this conversation's own summary. Other
        conversations only when sharing is turned on (off by default)."""
        settings = settings or {}
        note = f"\n\nSummary of the earlier conversation:\n{self.summary}" if self.summary else ""
        if not settings.get("share_across_sessions", False):
            return note
        lines = int(settings.get("index_lines", 15))
        others = [e for e in self._shareable(settings) if e["id"] != self.id]
        if lines and others:
            note += ("\n\nOther saved conversations (one line each; ask the user before relying on them):\n"
                     + "\n".join(f"- {e['name']}: {e['title']}" for e in others[:lines]))
        if request and settings.get("related", True):
            related = related_session(request, exclude=self.id, entries=others)
            if related:
                note += f"\n\nSummary of the related conversation '{related.name}':\n{related.summary[:3000]}"
                self.related = related.name
        return note

    def _shareable(self, settings):
        entries = load_index()
        if not settings.get("share_across_providers", False):
            # a GPT chat (named "openai-..." or "codex-...") never sees Claude chats, and the other way round
            mine = provider_of(self.name)
            entries = [e for e in entries if provider_of(e.get("name", "")) == mine]
        if settings.get("share_across_projects", False):
            return entries
        return [e for e in entries if e.get("project") == self.project]

    def history(self):
        return [dict(m) for m in self.messages]

    def add(self, user_text, answer, task_type):
        pair = [{"role": "user", "content": user_text}, {"role": "assistant", "content": answer}]
        self.messages += pair
        self._new += pair
        self.last_task_type = task_type

    def needs_summary(self, settings):
        size = len(self.summary) + sum(len(m["content"]) for m in self.messages)
        return size > settings["summarise_after_chars"] and len(self.messages) > settings["keep_recent_messages"]

    def compress(self, summarise, settings):
        """Summarise the older messages with summarise(old_summary, transcript) -> summary.
        Messages are never cut short: long transcripts go in chunks. Nothing is removed until
        every chunk has been summarised, so a failure keeps the original messages."""
        keep = settings["keep_recent_messages"]
        keep += keep % 2  # keep whole question-and-answer pairs
        old = self.messages[:-keep]
        if not old:
            return
        summary = self.summary
        for chunk in _chunks([f"{m['role'].upper()}: {m['content']}" for m in old], CHUNK_CHARS):
            summary = summarise(summary, chunk)  # may raise: then nothing has changed
        self.summary, self.messages = summary, self.messages[-keep:]
        self._compressed = True

    def save(self):
        _folder().mkdir(parents=True, exist_ok=True)
        with paths.named_lock("memory"):
            if self.file.exists():
                disk = json.loads(paths.read_text_shared(self.file))
                if int(disk.get("revision", 0)) != self.revision:
                    self._merge(disk)
            self.revision += 1
            paths.atomic_write_text(self.file, json.dumps(
                {"name": self.name, "project": self.project, "revision": self.revision, "summary": self.summary,
                 "messages": self.messages, "last_task_type": self.last_task_type}, indent=2))
            self._new, self._compressed = [], False
            update_index(self)

    def _merge(self, disk):
        """Another process saved this conversation since we read it: keep its work and add ours."""
        mine = list(self._new)
        if self._compressed:  # our summary covers older messages; keep the longer, newer-looking one
            summary = self.summary if len(self.summary) >= len(disk.get("summary", "")) else disk.get("summary", "")
        else:
            summary = disk.get("summary", "")
        self._load(disk)
        self.summary = summary
        self.messages = self.messages + mine

    def clear(self):
        with paths.named_lock("memory"):
            self.summary, self.messages, self.last_task_type = "", [], None
            if self.file.exists():
                paths.windows_retry(self.file.unlink)
            update_index(self, remove=True)


def _is_conversation(data):
    return isinstance(data, dict) and isinstance(data.get("messages", []), list) and \
        isinstance(data.get("summary", ""), str) and ("messages" in data or "summary" in data)


def adopt(name, project=None):
    """Bring an older conversation into a project, because you asked. It is renamed, never deleted.
    Refused when this project already has a conversation of that name with messages."""
    target = Session(name, project=project)
    with paths.named_lock("memory"):
        old = target._legacy_file()
        if old is None:
            raise ValueError(f"No older conversation called '{name}' is waiting to be adopted.")
        if target.file.exists() and not Session(name, project=project).is_empty:
            raise ValueError(f"This project already has a conversation called '{name}'. Clear it first or "
                             "use another project.")
        data = json.loads(paths.read_text_shared(old))
        data.update({"name": target.name, "project": target.project, "revision": 0, "migrated_from": old.name,
                     "adopted": True})
        paths.atomic_write_text(target.file, json.dumps(data, indent=2))
        paths.windows_retry(lambda: old.replace(old.with_suffix(".json.migrated")))
        adopted = Session(name, project=project)
        update_index(adopted)
        return adopted


def legacy_names():
    """Conversations from an earlier version that no project has opened yet."""
    folder = _folder()
    if not folder.exists():
        return []
    out = []
    for p in folder.glob("*.json"):
        if p.name.startswith("s-") or p.name == "index.json":
            continue
        try:
            if _is_conversation(json.loads(paths.read_text_shared(p))):
                out.append(p.stem)
        except (OSError, ValueError):
            continue
    return sorted(out)


def _chunks(lines, size):
    chunk, used = [], 0
    for line in lines:
        while len(line) > size:  # one very long message: split it, but keep all of it
            if chunk:
                yield "\n\n".join(chunk)
                chunk, used = [], 0
            yield line[:size]
            line = line[size:]
        if used + len(line) > size and chunk:
            yield "\n\n".join(chunk)
            chunk, used = [], 0
        chunk.append(line)
        used += len(line) + 2
    if chunk:
        yield "\n\n".join(chunk)


def _title(session):
    first = next((m["content"] for m in session.messages if m["role"] == "user"), "") or session.summary
    return re.sub(r"\s+", " ", first).strip()[:80] or "(empty)"


def _keywords(session):
    from .playbook import _tokens
    counts = {}
    for w in _tokens(_title(session) + " " + session.summary):
        counts[w] = counts.get(w, 0) + 1
    return [w for w, _ in sorted(counts.items(), key=lambda x: (-x[1], x[0]))[:KEYWORDS]]


def _index_files():
    return _index_folder() / "index.json", _index_folder() / "index.md"


def _session_files():
    folder = _folder()
    return sorted(folder.glob("s-*.json")) if folder.exists() else []


def load_index():
    """One entry per saved conversation, newest first. Built from the session files if missing."""
    f, _ = _index_files()
    try:
        entries = json.loads(paths.read_text_shared(f))
        if {e["id"] for e in entries} == {p.stem for p in _session_files()}:
            return entries
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return rebuild_index()


def rebuild_index():
    with paths.named_lock("memory"):
        entries = []
        for p in _session_files():
            try:
                data = json.loads(paths.read_text_shared(p))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict) or "name" not in data or "project" not in data:
                continue
            s = Session(data["name"], project=data["project"])
            entries.append(_entry(s, p.stat().st_mtime))
        _write_index(entries)
        return sorted(entries, key=lambda e: -e["updated"])


def _entry(s, updated=None):
    return {"id": s.id, "name": s.name, "project": s.project, "title": _title(s), "updated": updated or time.time(),
            "messages": len(s.messages), "summary_chars": len(s.summary), "keywords": _keywords(s)}


def update_index(session, remove=False):
    with paths.named_lock("memory"):
        f, _ = _index_files()
        try:
            entries = json.loads(paths.read_text_shared(f))
        except (OSError, ValueError):
            entries = None
        if entries is None:
            entries = rebuild_index()
        entries = [e for e in entries if e.get("id") != session.id]
        if not remove:
            entries.append(_entry(session))
        _write_index(entries)


def _write_index(entries):
    entries = sorted(entries, key=lambda e: -e["updated"])
    f, md = _index_files()
    f.parent.mkdir(parents=True, exist_ok=True)
    paths.atomic_write_text(f, json.dumps(entries, indent=2))
    lines = ["# Saved conversations", "", "One line per conversation, newest first. Each has its own file in "
             "../sessions/ (named by id).", ""]
    lines += [f"- **{e['name']}** ({time.strftime('%Y-%m-%d', time.localtime(e['updated']))}, "
              f"{e['messages']} messages): {e['title']}" for e in entries]
    paths.atomic_write_text(md, "\n".join(lines) + "\n")


def related_session(request, exclude=None, entries=None):
    """The one other conversation that clearly matches the request (most of its words), or None.
    It ranks the index's keywords only and opens just the winning conversation's file."""
    from .longctx import rank
    from .playbook import _tokens
    q = set(_tokens(request or ""))
    if len(q) < 2:
        return None
    parts = [(e["id"], " ".join(e.get("keywords") or []) + " " + e.get("title", ""))
             for e in (entries if entries is not None else load_index()) if e["id"] != exclude and e.get("summary_chars")]
    if not parts:
        return None
    best = rank(request, parts, k=1)
    if not best:
        return None
    sid, text = best[0]
    overlap = q & set(_tokens(text))
    if not (len(overlap) >= 2 and len(overlap) >= 0.4 * len(q)):
        return None
    entry = next(e for e in (entries or load_index()) if e["id"] == sid)
    return Session(entry["name"], project=entry.get("project"))


def list_sessions(project=None, all_projects=False):
    """The readable names of this project's saved conversations. Older conversations that no project
    has adopted are listed separately by legacy_names()."""
    here = _project(project)
    return sorted({e["name"] for e in load_index() if all_projects or e.get("project") == here})
