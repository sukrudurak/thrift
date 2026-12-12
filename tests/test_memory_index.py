"""Thrift memory and the learning log as an index plus topic files (roadmap item 12). No model calls."""

import json

from thrift_router import learning, ledger, memory, paths

SETTINGS = {"look_back": 20, "min_history": 3, "escalation_rate_to_start_higher": 0.6, "try_lower_step_every": 10}


def old_way(task_type):
    """The previous whole-ledger reading, kept here to prove the new one gives the same answer."""
    entries = ledger.read_all()
    feedback = {e["op_id"]: e["accepted"] for e in entries if e.get("kind") == "feedback"}
    out = []
    for e in entries:
        if e.get("kind") != "request" or e.get("task_type") != task_type:
            continue
        accepted = feedback.get(e.get("op_id"))
        verified = e.get("status") == "verified" or accepted is True
        if "status" not in e and accepted is None:
            verified = True
        if verified and accepted is not False:
            out.append(e["op_id"])
    return out


def req(op, task="code", status="verified", start=1, final=2):
    ledger.write({"kind": "request", "op_id": op, "task_type": task, "status": status,
                  "start_step": start, "final_step": final})


def test_learning_matches_the_old_whole_ledger_reading():
    for i in range(6):
        req(f"op{i}", status="verified" if i % 2 == 0 else "accepted_unverified")
    req("w1", task="writing")
    ledger.write({"kind": "feedback", "op_id": "op0", "accepted": False})
    ledger.write({"kind": "feedback", "op_id": "op1", "accepted": True})
    ledger.write({"kind": "request", "op_id": "legacy", "task_type": "code", "start_step": 1, "final_step": 2})
    assert [r["op_id"] for r in learning.evidence("code")] == old_way("code") == ["op1", "op2", "op4", "legacy"]
    assert [r["op_id"] for r in learning.evidence("writing")] == ["w1"]


def test_only_the_new_part_of_the_ledger_is_read_and_topics_are_separate():
    req("a")
    learning.sync()
    first = json.loads((paths.data_dir() / "learning" / "index.json").read_text())["offset"]
    req("b")
    idx = learning.sync()
    assert idx["offset"] > first and idx["task_types"]["code"]["requests"] == 2
    assert (paths.data_dir() / "learning" / "code.jsonl").read_text().count('"request"') == 2


def test_learned_start_step_still_learns():
    for i in range(5):
        req(f"x{i}", start=1, final=3)
    step, note = ledger.learned_start_step("code", 1, SETTINGS)
    assert step == 3 and "learned from verified results" in note


def test_a_half_written_last_line_is_read_next_time():
    req("a")
    with ledger.ledger_file().open("a", encoding="utf-8") as f:
        f.write('{"kind": "request", "op_id": "half"')
    learning.sync()
    with ledger.ledger_file().open("a", encoding="utf-8") as f:
        f.write(', "task_type": "code", "status": "verified", "start_step": 1, "final_step": 1}\n')
    assert "half" in [r["op_id"] for r in learning.evidence("code")]


def test_a_replaced_ledger_starts_the_index_again():
    req("a")
    learning.sync()
    ledger.ledger_file().write_text("")
    req("z")
    assert [r["op_id"] for r in learning.evidence("code")] == ["z"]


def session(name, user, summary=""):
    s = memory.Session(name)
    s.add(user, "answer", "code")
    s.summary = summary
    s.save()
    return s


def test_sessions_get_an_index_and_old_session_files_keep_working():
    folder = paths.data_dir() / "sessions"
    folder.mkdir(parents=True)
    (folder / "old.json").write_text(json.dumps({"summary": "", "messages": [
        {"role": "user", "content": "An old chat about CSV imports"}, {"role": "assistant", "content": "ok"}]}))
    session("new", "Plan the ClassRoar launch")
    assert memory.list_sessions() == ["new"] and memory.legacy_names() == ["old"]
    assert memory.Session("old").messages == [] and memory.Session("old").legacy   # never opened by itself
    old = memory.adopt("old")                                                      # only when you say so
    assert old.messages[0]["content"].startswith("An old")
    assert sorted(e["name"] for e in memory.load_index()) == ["new", "old"]
    assert "**old**" in (paths.data_dir() / "memory-index" / "index.md").read_text()


def test_a_request_gets_the_index_and_only_a_clearly_related_summary():
    session("csv", "ClassRoar CSV importer", "We chose quoted answer keys like 1,3 for multi-answer CSV questions.")
    session("trip", "Holiday plans", "Booked trains to Edinburgh for the half term.")
    current = memory.Session("now")
    note = current.system_note("How do we quote multi-answer keys in the ClassRoar CSV importer?",
                               {"share_across_sessions": True, "index_lines": 15, "related": True})
    assert "- csv: ClassRoar CSV importer" in note and "- trip: Holiday plans" in note
    assert "Summary of the related conversation 'csv'" in note and "Edinburgh" not in note
    plain = memory.Session("now").system_note("What's the weather like?", {"share_across_sessions": True,
                                                                          "index_lines": 15})
    assert "related conversation" not in plain


def test_the_index_can_be_switched_off():
    session("csv", "ClassRoar CSV importer", "Quoted keys.")
    assert memory.Session("now").system_note("ClassRoar CSV keys", {"index_lines": 0}) == ""


def test_clearing_a_session_removes_it_from_the_index():
    s = session("tmp", "temporary")
    s.clear()
    assert "tmp" not in [e["name"] for e in memory.load_index()]
