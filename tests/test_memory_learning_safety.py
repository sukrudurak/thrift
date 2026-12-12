"""Memory and learning stabilisation (ChatGPT review H04, H05, M10-M14). No paid calls."""

import json
import multiprocessing
import os
import time

import pytest

from thrift_router import Thrift, learning, ledger, memory, paths
from thrift_router.demo_client import DemoClient


class Recording(DemoClient):
    """Keeps every system prompt and message the provider would receive."""

    def __init__(self):
        super().__init__()
        self.sent = []
        create = self.messages.create

        def rec(**kw):
            self.sent.append(json.dumps({"system": kw.get("system"), "messages": kw.get("messages")}))
            return create(**kw)
        self.messages.create = rec


def chat(name, user, summary="", project=None):
    s = memory.Session(name, project=project)
    s.add(user, "answer", "code")
    s.summary = summary
    s.save()
    return s


# ---------------------------------------------------------------- H04 / M10 ids, collisions, metadata

def test_names_that_used_to_collide_are_separate_conversations():
    for name in ("a/b", "a_b", "a b", "index", "index.json"):
        chat(name, f"secret of {name}")
    for name in ("a/b", "a_b", "a b", "index", "index.json"):
        s = memory.Session(name)
        assert s.messages[0]["content"] == f"secret of {name}" and len(s.messages) == 2
    assert sorted(memory.list_sessions()) == sorted(["a/b", "a_b", "a b", "index", "index.json"])
    assert not (paths.data_dir() / "sessions" / "index.json").exists()   # metadata lives apart


def test_other_conversations_never_reach_the_provider_by_default():
    chat("private", "PRIVATE-TITLE salary negotiation notes", "PRIVATE-MARKER salary figures and plans")
    client = Recording()
    t = Thrift(client=client, demo=True)
    t.ask("Write a short poem about private salary negotiation notes", session="work", mode="write")
    sent = "\n".join(client.sent)
    assert client.sent and "PRIVATE-MARKER" not in sent and "PRIVATE-TITLE" not in sent
    assert "Other saved conversations" not in sent


def test_sharing_is_opt_in_and_stays_inside_the_project_unless_widened(tmp_path):
    chat("csv-here", "ClassRoar CSV importer keys", "Quoted multi-answer keys for the importer.", project=tmp_path / "a")
    chat("csv-there", "ClassRoar CSV importer elsewhere", "OTHER-PROJECT quoted keys.", project=tmp_path / "b")
    me = memory.Session("now", project=tmp_path / "a")
    q = "How are multi-answer keys quoted in the ClassRoar CSV importer?"
    assert me.system_note(q, {}) == ""
    shared = me.system_note(q, {"share_across_sessions": True})
    assert "csv-here" in shared and "csv-there" not in shared and "OTHER-PROJECT" not in shared
    wide = memory.Session("now", project=tmp_path / "a").system_note(q, {"share_across_sessions": True,
                                                                         "share_across_projects": True})
    assert "csv-there" in wide


def test_old_session_files_are_adopted_only_when_asked_and_keep_their_messages():
    folder = paths.data_dir() / "sessions"
    folder.mkdir(parents=True)
    (folder / "my_chat.json").write_text(json.dumps({"summary": "old summary", "messages": [
        {"role": "user", "content": "hello"}, {"role": "assistant", "content": "hi"}]}))
    (folder / "index.json").write_text("[]")  # the 0.23.0 index: metadata, not a conversation
    assert memory.Session("my_chat").messages == []          # not adopted just by opening it
    s = memory.adopt("my_chat")
    assert s.summary == "old summary" and len(s.messages) == 2
    assert (folder / "my_chat.json.migrated").exists() and "index.json" not in memory.list_sessions()
    assert memory.legacy_names() == []


# ---------------------------------------------------------------- M13 concurrent saves

def _append(home, n, tag):
    paths.set_data_dir(home)
    for i in range(n):
        s = memory.Session("shared")
        s.add(f"{tag}-{i}", "ok", "write")
        s.save()


def test_two_processes_adding_to_one_conversation_lose_nothing(data_dir):
    ctx = multiprocessing.get_context("spawn")
    procs = [ctx.Process(target=_append, args=(data_dir, 15, tag)) for tag in ("A", "B")]
    for p in procs:
        p.start()
    for p in procs:
        p.join(120)
    users = [m["content"] for m in memory.Session("shared").messages if m["role"] == "user"]
    assert sorted(users) == sorted([f"A-{i}" for i in range(15)] + [f"B-{i}" for i in range(15)])


def test_a_stale_copy_is_merged_not_overwritten():
    first = memory.Session("x")
    second = memory.Session("x")
    first.add("one", "a", "write")
    first.save()
    second.add("two", "b", "write")
    second.save()
    assert [m["content"] for m in memory.Session("x").messages if m["role"] == "user"] == ["one", "two"]


# ---------------------------------------------------------------- M11 summaries keep everything

def test_long_messages_are_summarised_in_chunks_not_cut_short():
    s = memory.Session("long")
    big = "START " + "x" * 30000 + " MIDDLE " + "y" * 30000 + " END"
    s.add(big, "fine", "write")
    s.add("q2", "a2", "write")
    seen = []
    s.compress(lambda old, chunk: (seen.append(chunk), old + "|")[1], {"keep_recent_messages": 2})
    joined = "".join(seen)
    assert "START" in joined and "MIDDLE" in joined and "END" in joined and len(seen) > 1
    assert all(len(c) <= memory.CHUNK_CHARS for c in seen)


def test_a_failed_summary_keeps_the_original_messages():
    s = memory.Session("keep")
    for i in range(5):
        s.add(f"q{i}", f"a{i}", "write")

    def boom(old, chunk):
        raise RuntimeError("summary failed")
    with pytest.raises(RuntimeError):
        s.compress(boom, {"keep_recent_messages": 2})
    assert len(s.messages) == 10 and s.summary == ""


# ---------------------------------------------------------------- M12 related search reads the index only

def test_related_search_opens_only_the_winning_conversation(monkeypatch):
    for i in range(300):
        chat(f"chat-{i}", f"Topic number {i} about gardening tomatoes", f"Notes {i} on soil and watering")
    chat("csv", "ClassRoar CSV importer", "We chose quoted answer keys like 1,3 for multi-answer CSV questions.")
    opened = []
    real = memory.Session._load

    def spy(self, data):
        opened.append(self.name)
        return real(self, data)
    monkeypatch.setattr(memory.Session, "_load", spy)
    started = time.perf_counter()
    found = memory.related_session("How do we quote multi-answer keys in the ClassRoar CSV importer?")
    took = time.perf_counter() - started
    assert found.name == "csv" and opened == ["csv"]
    assert took < 2.0  # 301 conversations, ranked from the index alone


# ---------------------------------------------------------------- H05 / M14 learning evidence

def req(op, task="code", status="verified"):
    ledger.write({"kind": "request", "op_id": op, "task_type": task, "status": status, "start_step": 1,
                  "final_step": 2})


def ids(task="code"):
    return [r["op_id"] for r in learning.evidence(task)]


def test_a_crash_after_filing_but_before_the_index_moves_on_does_not_duplicate():
    req("a")
    req("b")
    learning.sync()
    index_file = paths.data_dir() / "learning" / "index.json"
    index_file.write_text(json.dumps({**json.loads(index_file.read_text()), "offset": 0}))  # index never moved on
    assert ids() == ["a", "b"]
    lines = (paths.data_dir() / "learning" / "code.jsonl").read_text().splitlines()
    assert len(lines) == 2


def test_repeated_sync_is_idempotent_and_a_rebuild_gives_the_same_answer():
    for i in range(20):
        req(f"op{i}", status="verified" if i % 3 else "accepted_unverified")
    ledger.write({"kind": "feedback", "op_id": "op4", "accepted": False})
    first = ids()
    for _ in range(3):
        learning.sync()
    assert ids() == first
    learning._reset()
    assert ids() == first


def _sync_many(home, n):
    paths.set_data_dir(home)
    for _ in range(n):
        learning.sync()


def test_concurrent_syncs_never_duplicate_evidence(data_dir):
    for i in range(200):
        req(f"op{i}")
    ctx = multiprocessing.get_context("spawn")
    procs = [ctx.Process(target=_sync_many, args=(data_dir, 5)) for _ in range(3)]
    for p in procs:
        p.start()
    for p in procs:
        p.join(120)
    lines = (paths.data_dir() / "learning" / "code.jsonl").read_text().splitlines()
    assert len(lines) == 200 and len({json.loads(x)["eid"] for x in lines}) == 200


def test_feedback_on_a_very_old_request_still_counts():
    req("first")
    for i in range(2001):
        req(f"later{i}", task="write")
    learning.sync()
    ledger.write({"kind": "feedback", "op_id": "first", "accepted": False})
    assert "first" not in ids()


def test_an_index_from_0_23_is_rebuilt_once_with_ids():
    req("a")
    folder = paths.data_dir() / "learning"
    folder.mkdir(parents=True)
    (folder / "index.json").write_text(json.dumps({"offset": 0, "size": 0, "task_types": {}, "ops": {}}))
    (folder / "code.jsonl").write_text(json.dumps({"kind": "request", "op_id": "a", "status": "verified"}) + "\n")
    assert ids() == ["a"]


# ---------------------------------------------------------------- follow-up review: project identity

def test_the_same_conversation_name_in_two_projects_never_shares_history(tmp_path, monkeypatch):
    a, b = tmp_path / "project-a", tmp_path / "project-b"
    a.mkdir()
    b.mkdir()
    client = Recording()
    t = Thrift(client=client, demo=True)
    monkeypatch.chdir(a)
    t.ask("Remember PROJECT-A-SECRET for later please", session="default", mode="write")
    monkeypatch.chdir(b)
    client.sent.clear()
    t.ask("What did I ask you to remember?", session="default", mode="write")
    assert client.sent and "PROJECT-A-SECRET" not in "\n".join(client.sent)
    assert memory.Session("default", project=a).messages and not memory.Session("default", project=b).messages[:-2]
    assert memory.session_id("default", a) != memory.session_id("default", b)
    assert memory.list_sessions(project=a) == ["default"] and memory.list_sessions(project=tmp_path) == []


def test_a_real_0_23_index_is_never_adopted_as_a_conversation():
    folder = paths.data_dir() / "sessions"
    folder.mkdir(parents=True)
    old_index = [{"name": "x", "title": "t", "updated": 1, "messages": 2, "summary_chars": 0}]
    (folder / "index.json").write_text(json.dumps(old_index))
    s = memory.Session("index")
    assert s.messages == [] and s.summary == ""
    assert json.loads((folder / "index.json").read_text()) == old_index      # left untouched
    s.add("hello", "hi", "write")
    s.save()
    assert memory.Session("index").messages[0]["content"] == "hello"
    assert "index" in memory.list_sessions() and json.loads((folder / "index.json").read_text()) == old_index


# ---------------------------------------------------------------- third review: no automatic ownership

def test_an_older_conversation_never_reaches_a_project_that_did_not_adopt_it(tmp_path, monkeypatch):
    folder = paths.data_dir() / "sessions"
    folder.mkdir(parents=True)
    (folder / "default.json").write_text(json.dumps({"summary": "LEGACY-SECRET summary", "messages": [
        {"role": "user", "content": "LEGACY-SECRET question"}, {"role": "assistant", "content": "ok"}]}))
    proj = tmp_path / "p"
    proj.mkdir()
    monkeypatch.chdir(proj)
    client = Recording()
    t = Thrift(client=client, demo=True)
    t.ask("Hello there, what do you know?", session="default", mode="write")
    assert client.sent and "LEGACY-SECRET" not in "\n".join(client.sent)
    assert (folder / "default.json").exists()                        # still waiting, untouched


def test_adopting_refuses_to_overwrite_a_project_conversation(tmp_path):
    folder = paths.data_dir() / "sessions"
    folder.mkdir(parents=True)
    (folder / "notes.json").write_text(json.dumps({"summary": "", "messages": [
        {"role": "user", "content": "old"}, {"role": "assistant", "content": "x"}]}))
    chat("notes", "new work here")
    with pytest.raises(ValueError, match="already has"):
        memory.adopt("notes")
    with pytest.raises(ValueError, match="No older"):
        memory.adopt("missing")


def test_the_memory_command_lists_and_adopts(capsys):
    from thrift_router import cli
    folder = paths.data_dir() / "sessions"
    folder.mkdir(parents=True)
    (folder / "old.json").write_text(json.dumps({"summary": "s", "messages": []}))
    cli.main(["memory", "legacy"])
    assert "old" in capsys.readouterr().out
    assert cli.main(["memory", "adopt", "old"]) == 0
    assert "now belongs to" in capsys.readouterr().out
