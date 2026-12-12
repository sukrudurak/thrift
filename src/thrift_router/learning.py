"""
learning.py - the learning log as a small index plus one topic file per task type.

Thrift learns a better starting step for each task type from verified results. Before, every
request read the whole ledger. Now:

  learning/index.json      a small index: per task type how many results, and where in the
                           ledger it has read up to (the ledger only ever grows)
  learning/TASK.jsonl      that task type's evidence: requests and later feedback on them

A request reads only the new part of the ledger and its own topic file. The first time, the
index is built from the existing ledger, so older ledgers keep working with the same results.
"""

import hashlib
import json

from . import ledger, paths

KEEP_OPS = 2000  # op -> task type, so later feedback lands in the right topic file


def _folder():
    return paths.data_dir() / "learning"


def _load_index():
    try:
        return json.loads(paths.read_text_shared(_folder() / "index.json"))
    except (OSError, ValueError):
        return {"offset": 0, "size": 0, "task_types": {}, "ops": {}}


def _safe(task_type):
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in str(task_type))[:60] or "other"


def sync():
    """Read the ledger from where the index stopped and file new evidence by task type."""
    f = ledger.ledger_file()
    index = _load_index()
    if not f.exists():
        return index
    size = f.stat().st_size
    with f.open("rb") as fh:
        head = hashlib.sha1(fh.read(256)).hexdigest()  # the ledger's first bytes never change unless it's replaced
    if size < index.get("offset", 0) or (index.get("head") and index["head"] != head and index["offset"]):
        for old in _folder().glob("*.jsonl"):
            old.unlink()
        index = {"offset": 0, "size": 0, "task_types": {}, "ops": {}}
    if size == index["offset"] and index.get("head") == head:
        return index
    with ledger.locked():
        with f.open("rb") as fh:
            fh.seek(index["offset"])
            data = fh.read()
    end = data.rfind(b"\n") + 1  # only whole lines: a line still being written is read next time
    new = {}
    for raw in data[:end].decode("utf-8", errors="ignore").splitlines():
        try:
            e = json.loads(raw)
        except ValueError:
            continue
        if e.get("kind") == "request" and e.get("task_type"):
            t = e["task_type"]
            index["ops"][e.get("op_id")] = t
            new.setdefault(t, []).append({"kind": "request", "op_id": e.get("op_id"), "status": e.get("status"),
                                          "start_step": e.get("start_step"), "final_step": e.get("final_step"),
                                          "has_status": "status" in e})
        elif e.get("kind") == "feedback" and e.get("op_id") in index["ops"]:
            t = index["ops"][e["op_id"]]
            new.setdefault(t, []).append({"kind": "feedback", "op_id": e["op_id"], "accepted": e.get("accepted")})
    _folder().mkdir(parents=True, exist_ok=True)
    for t, rows in new.items():
        with (_folder() / f"{_safe(t)}.jsonl").open("a", encoding="utf-8") as out:
            out.write("".join(json.dumps(r) + "\n" for r in rows))
        info = index["task_types"].setdefault(t, {"requests": 0})
        info["requests"] += sum(1 for r in rows if r["kind"] == "request")
    if len(index["ops"]) > KEEP_OPS:
        index["ops"] = dict(list(index["ops"].items())[-KEEP_OPS:])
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
    rows = [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines() if x.strip()]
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
