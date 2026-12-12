"""Usage X-ray on hand-made Claude Code session logs. Zero model calls."""

import json
from datetime import datetime, timedelta, timezone

from thrift_router.audit import xray as xr

T0 = datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc)


def use(i, name, **inp):
    return {"type": "assistant", "timestamp": (T0 + timedelta(seconds=i)).isoformat(),
            "message": {"role": "assistant", "content": [{"type": "tool_use", "id": f"t{i}", "name": name, "input": inp}]}}


def result(i, text, error=False):
    return {"type": "user", "timestamp": (T0 + timedelta(seconds=i, milliseconds=500)).isoformat(),
            "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"t{i}", "content": text,
                                                     "is_error": error}]}}


def write(tmp_path, rows, name="abcdef12-session.jsonl"):
    f = tmp_path / name
    f.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return f


def test_unchanged_file_read_many_times_is_reported(tmp_path):
    rows = []
    for i in range(6):
        rows += [use(i, "Read", file_path="/p/src/core.py"), result(i, "x" * 100)]
    s = xr.read_session(write(tmp_path, rows))
    f = xr.xray([s])
    assert f[0]["kind"] == "repeated_read"
    assert "core.py was read 6 times" in f[0]["observation"] and "5 of those reads" in f[0]["observation"]
    assert "%" not in f[0]["observation"]                      # never a share of the allowance


def test_reads_after_edits_are_not_called_unchanged(tmp_path):
    rows = []
    for i in range(0, 12, 2):
        rows += [use(i, "Read", file_path="/p/a.py"), result(i, f"version {i}"),  # each read sees new text
                 use(i + 1, "Edit", file_path="/p/a.py"), result(i + 1, "ok")]
    s = xr.read_session(write(tmp_path, rows))
    assert not [f for f in xr.xray([s]) if f["kind"] == "repeated_read"]


def test_the_same_error_repeated_is_reported_without_its_text(tmp_path):
    rows = []
    for i in range(4):
        rows += [use(i, "Bash", command="pytest"), result(i, f"AssertionError: expected 3 got {i}\ntrace...", True)]
    s = xr.read_session(write(tmp_path, rows))
    f = [x for x in xr.xray([s]) if x["kind"] == "repeated_error"][0]
    assert "The same Bash error (fingerprint" in f["observation"] and "appeared 4 times" in f["observation"]
    assert "AssertionError" not in json.dumps(xr.xray([s]))          # error text may be private: never kept


def test_large_tool_output_is_reported_as_an_estimate(tmp_path):
    s = xr.read_session(write(tmp_path, [use(1, "Bash", command="cat big.log"), result(1, "y" * 60000)]))
    f = [x for x in xr.xray([s]) if x["kind"] == "large_output"][0]
    assert "60,000 characters" in f["observation"] and "estimate" in f["uncertainty"]


def test_thrift_benchmark_calls_during_a_session_are_reported(tmp_path):
    rows = [use(0, "Read", file_path="/p/a.py"), result(0, "ok"), use(600, "Read", file_path="/p/b.py"), result(600, "ok")]
    s = xr.read_session(write(tmp_path, rows))
    ledger = [{"kind": "call", "role": "benchmark", "time": (T0 + timedelta(seconds=120)).isoformat()},
              {"kind": "call", "role": "answer", "time": (T0 + timedelta(seconds=130)).isoformat()},
              {"kind": "call", "role": "benchmark", "time": (T0 + timedelta(hours=3)).isoformat()}]
    f = [x for x in xr.xray([s], ledger) if x["kind"] == "overlap"][0]
    assert "Thrift made 1 optional call(s)" in f["observation"]


def test_account_readings_stay_separate_from_task_findings(tmp_path):
    s = xr.read_session(write(tmp_path, [use(1, "Read", file_path="/p/a.py"), result(1, "ok")]))
    f = xr.xray([s], readings={"five_hour": {"used_percentage": 64.0}})
    acc = [x for x in f if x["kind"] == "account"][0]
    assert "64% used" in acc["observation"] and "does not show which task used it" in acc["uncertainty"]


def test_the_conversation_text_is_not_kept(tmp_path):
    secret = "my private lesson plan text"
    s = xr.read_session(write(tmp_path, [use(1, "Read", file_path="/p/a.py"), result(1, secret)]))
    assert secret not in json.dumps(s, default=str)


def test_report_text_with_no_sessions():
    assert "No Claude Code session logs found" in xr.to_text("demo", [], [], 7)



# ---------------------------------------------------------------- review fixes (PR #2)

def test_failed_reads_are_not_counted_as_reads(tmp_path):
    rows = []
    for i in range(4):
        rows += [use(i, "Read", file_path="/p/missing.py"), result(i, "File does not exist.", True)]
    s = xr.read_session(write(tmp_path, rows))
    assert s["reads"]["/p/missing.py"] == 0
    assert not [f for f in xr.xray([s]) if f["kind"] == "repeated_read"]


def test_a_change_made_with_bash_is_not_called_unchanged(tmp_path):
    rows = [use(0, "Read", file_path="/p/a.py"), result(0, "old"), use(1, "Bash", command="sed -i s/a/b/ /p/a.py"),
            result(1, ""), use(2, "Read", file_path="/p/a.py"), result(2, "new"),
            use(3, "Read", file_path="/p/a.py"), result(3, "newer")]
    s = xr.read_session(write(tmp_path, rows))
    assert s["unchanged_reads"]["/p/a.py"] == 0


def test_errors_are_grouped_per_tool(tmp_path):
    rows = [use(0, "Bash", command="x"), result(0, "Permission denied", True),
            use(1, "Bash", command="x"), result(1, "Permission denied", True),
            use(2, "Read", file_path="/p/a"), result(2, "Permission denied", True)]
    s = xr.read_session(write(tmp_path, rows))
    assert sorted(s["errors"].values()) == [1, 2]


def test_old_entries_in_a_resumed_session_are_left_out(tmp_path):
    old = T0 - timedelta(days=30)
    rows = [{**use(0, "Read", file_path="/p/a.py"), "timestamp": old.isoformat()},
            use(1, "Read", file_path="/p/b.py"), result(1, "ok")]
    s = xr.read_session(write(tmp_path, rows), since=T0 - timedelta(days=3))
    assert s["tools"]["Read"] == 1


def test_command_only_sessions_are_kept(tmp_path, monkeypatch):
    rows = [{"type": "user", "timestamp": T0.isoformat(),
             "message": {"role": "user", "content": "<command-name>/tools:review</command-name>"}}]
    f = write(tmp_path, rows)
    monkeypatch.setattr(xr, "project_transcript_dirs", lambda p: [tmp_path])
    sessions = xr.read_sessions(tmp_path, days=36500)
    assert len(sessions) == 1 and sessions[0]["commands"]["tools:review"] == 1


def test_benchmark_context_calls_count_as_optional(tmp_path):
    rows = [use(0, "Read", file_path="/p/a.py"), result(0, "ok"), use(600, "Read", file_path="/p/b.py"), result(600, "ok")]
    s = xr.read_session(write(tmp_path, rows))
    ledger = [{"kind": "call", "role": "receptionist", "context": "benchmark",
               "time": (T0 + timedelta(seconds=120)).isoformat()}]
    assert [x for x in xr.xray([s], ledger) if x["kind"] == "overlap"]


def test_simulated_readings_are_labelled(tmp_path):
    s = xr.read_session(write(tmp_path, [use(0, "Read", file_path="/p/a.py"), result(0, "ok")]))
    f = [x for x in xr.xray([s], readings={"five_hour": {"used_percentage": 40, "source": "simulated"}})
         if x["kind"] == "account"][0]
    assert "SIMULATED" in f["observation"]
