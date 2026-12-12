"""
learning.py - the learning log as a small index plus one topic file per task type.

Thrift learns a better starting step for each task type from verified results. Before, every
request read the whole ledger. Now:

  learning/index.json      a small index: per task type how many results, and where in the
                           ledger it has read up to (the ledger only ever grows)
  learning/TASK.jsonl      that task type's evidence: requests and later feedback on them

A request reads only the new part of the ledger and its own topic file. The first time, the
index is built from the existing ledger, so older ledgers keep working with the same results.

Safety: the whole sync (read the position, append evidence, move the position on) runs under one
lock, so two processes can't file the same rows. Every row carries its ledger position as a
stable id ("eid"); rows already filed are skipped, and reading ignores duplicates, so a crash
between appending and saving the index can't double-count anything. Operation -> task type
mappings are kept in learning/ops.jsonl for good, so feedback on an old request still counts.
"""

import hashlib
import json

from . import ledger, paths

def _folder():
    return paths.data_dir() / "learning"


def _empty():
    return {"offset": 0, "size": 0, "task_types": {}, "version": 2}


def _load_index():
    try:
        index = json.loads(paths.read_text_shared(_folder() / "index.json"))
    except (OSError, ValueError):
        return _empty()
    if index.get("version") != 2:  # an index from 0.23.0: rebuild once, with ids
        _reset()
        return _empty()
    return index


def _reset():
    for old in list(_folder().glob("*.jsonl")) + [_folder() / "index.json"]:
        if old.exists():
            paths.windows_retry(old.unlink)


def _safe(task_type):
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in str(task_type))[:60] or "other"


def _ops():
    """Every operation's task type, kept for good (feedback can come long after the request)."""
    f = _folder() / "ops.jsonl"
    ops = {}
    if f.exists():
        for line in paths.read_text_shared(f).splitlines():
            try:
                row = json.loads(line)
                ops[row["op"]] = row["t"]
            except (ValueError, KeyError, TypeError):
                continue
    return ops


def _filed_ids(task_type):
    f = _folder() / f"{_safe(task_type)}.jsonl"
    ids = set()
    if f.exists():
        for line in paths.read_text_shared(f).splitlines():
            try:
                ids.add(json.loads(line).get("eid"))
            except ValueError:
                continue
    return ids


def sync():
    """Read the ledger from where the index stopped and file new evidence by task type."""
    f = ledger.ledger_file()
    with paths.named_lock("learning"):
        index = _load_index()
        if not f.exists():
            return index
        size = f.stat().st_size
        with f.open("rb") as fh:
            head = hashlib.sha1(fh.read(256)).hexdigest()  # the ledger's first bytes never change unless replaced
        if size < index.get("offset", 0) or (index.get("head") and index["head"] != head and index["offset"]):
            _reset()
            index = _empty()
        if size == index["offset"] and index.get("head") == head:
            return index
        with ledger.locked():
            with f.open("rb") as fh:
                fh.seek(index["offset"])
                data = fh.read()
        end = data.rfind(b"\n") + 1  # only whole lines: a line still being written is read next time
        ops = _ops()
        new, new_ops, pos = {}, [], index["offset"]
        for raw in data[:end].split(b"\n")[:-1] if end else []:
            eid = pos  # the line's ledger position: stable while the ledger only grows
            pos += len(raw) + 1
            try:
                e = json.loads(raw.decode("utf-8", errors="ignore"))
            except ValueError:
                continue
            if e.get("kind") == "request" and e.get("task_type"):
                t = e["task_type"]
                if e.get("op_id") and ops.get(e["op_id"]) != t:
                    ops[e["op_id"]] = t
                    new_ops.append({"op": e["op_id"], "t": t})
                new.setdefault(t, []).append({"eid": eid, "kind": "request", "op_id": e.get("op_id"),
                                              "status": e.get("status"), "start_step": e.get("start_step"),
                                              "final_step": e.get("final_step"), "has_status": "status" in e})
            elif e.get("kind") == "feedback" and e.get("op_id") in ops:
                t = ops[e["op_id"]]
                new.setdefault(t, []).append({"eid": eid, "kind": "feedback", "op_id": e["op_id"],
                                              "accepted": e.get("accepted")})
        _folder().mkdir(parents=True, exist_ok=True)
        if new_ops:
            with (_folder() / "ops.jsonl").open("a", encoding="utf-8") as out:
                out.write("".join(json.dumps(r) + "\n" for r in new_ops))
        for t, rows in new.items():
            filed = _filed_ids(t)  # rows filed before a crash, before the index moved on
            rows = [r for r in rows if r["eid"] not in filed]
            if rows:
                with (_folder() / f"{_safe(t)}.jsonl").open("a", encoding="utf-8") as out:
                    out.write("".join(json.dumps(r) + "\n" for r in rows))
            info = index["task_types"].setdefault(t, {"requests": 0})
            info["requests"] += sum(1 for r in rows if r["kind"] == "request")
        index["offset"] += end
        index["size"] = size
        if index["offset"] >= 256 or not index.get("head"):
            with f.open("rb") as fh:
                index["head"] = hashlib.sha1(fh.read(256)).hexdigest()
        paths.atomic_write_text(_folder() / "index.json", json.dumps(index))
        return index


def evidence(task_type):
    """This task type's requests, with feedback applied, oldest first (the same rule as before)."""
    sync()
    f = _folder() / f"{_safe(task_type)}.jsonl"
    if not f.exists():
        return []
    rows, seen = [], set()
    for line in paths.read_text_shared(f).splitlines():
        if not line.strip():
            continue
        try:
            r = json.loads(line)
        except ValueError:
            continue  # a half-written last line after a crash
        if r.get("eid") in seen:
            continue
        seen.add(r.get("eid"))
        rows.append(r)
    feedback = {r["op_id"]: r["accepted"] for r in rows if r["kind"] == "feedback"}
    history = []
    for r in rows:
        if r["kind"] != "request":
            continue
        accepted = feedback.get(r["op_id"])
        verified = r.get("status") == "verified" or accepted is True
        if not r.get("has_status") and accepted is None:
            verified = True  # v0.2/v0.3 entries: keep the old behaviour for them
        if verified and accepted is not False:
            history.append(r)
    return history
