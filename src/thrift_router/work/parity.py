"""parity.py - Thrift Feature Parity Auditor (capability 11).

Compares the features a project says it has with what the code actually contains. Features and their
evidence criteria live in a file you keep in the project (FEATURES.json by default):

  {"features": [
    {"id": "verify", "name": "Thrift Verify", "kind": "native",
     "criteria": [
       {"type": "file",    "value": "src/thrift_router/work/verify.py"},
       {"type": "symbol",  "value": "src/thrift_router/work/verify.py::run"},
       {"type": "test",    "value": "tests/test_work_verify.py::test_verified_needs_evidence"},
       {"type": "doc",     "value": "README.md::Thrift Verify"},
       {"type": "command", "value": "thrift-router work verify --help"}]}]}

How completion is calculated (documented, so the number means the same every time): each criterion is
either met or not; a feature's completion is met criteria / all criteria; the project's is the same over
every criterion of every feature. A feature is "complete" only at 100%. "missing" means 0%. A criterion
that can't be checked (a command when you didn't allow commands) counts as not met, so the percentage can
only be pulled down by what wasn't checked, never pushed up.

A test criterion is met only when the test exists and, if the Regression Guardian has a recent run with
per-test results, it passed there. A command criterion runs only with --run-commands, because the file
is part of the project and its commands are treated like any other file's text.

Native or wrapper: a feature marked "native" whose files mostly hand work to another program is reported
as a compatibility wrapper. Each audit is kept, so progress across sessions shows as a history.
"""

import re
from pathlib import Path

from . import common

FILE = "FEATURES.json"


def load(project, path=None):
    root = Path(project)
    data = common.read_json(root / (path or FILE))
    if not data or not isinstance(data.get("features"), list):
        raise ValueError(f"No {path or FILE} with a 'features' list in {root}.")
    return data["features"]


def _symbol(root, value):
    f, _, name = value.partition("::")
    text = common.read_text(Path(root) / f)
    last = name.split(".")[-1]
    pat = rf"(?m)^\s*(def|class|async def)\s+{re.escape(last)}\b|export\s+(default\s+)?(async\s+)?(function|class|const|let)\s+{re.escape(last)}\b"
    return bool(text) and bool(re.search(pat, text))


def _test(root, value, results):
    f, _, name = value.partition("::")
    text = common.read_text(Path(root) / f)
    if not re.search(rf"(?m)^\s*(async\s+)?def\s+{re.escape(name)}\b|(it|test)\(\s*['\"]{re.escape(name)}", text):
        return False, "test not found"
    if results:
        hits = [v for k, v in results.items() if k.endswith("::" + name)]
        if hits:
            return hits[0]["state"] == "passed", f"{hits[0]['state']} in the last recorded run"
    return True, "exists (no recorded run to check it passed)"


def _wrapper(root, files):
    """Share of a feature's code lines that start other programs."""
    total = calls = 0
    for f in files:
        for ln in common.read_text(Path(root) / f).splitlines():
            if ln.strip() and not ln.strip().startswith("#"):
                total += 1
                if re.search(r"subprocess\.|os\.system|child_process|execSync|spawn\(", ln):
                    calls += 1
    return (calls / total) if total else 0.0


def audit(project=".", path=None, run_commands=False, config=None):
    common.require("parity", config)
    root = common.project_root(project)
    feats = load(root, path)
    last = common.read_json(common.state_dir(root) / "regress" / "last.json")
    base = common.read_json(common.state_dir(root) / "regress" / "baseline.json")
    results = None
    for r in (last, base):
        if r and r.get("tests"):
            results = r["tests"]
            break
    rows, met_all, total_all = [], 0, 0
    for feat in feats:
        crit = []
        for c in feat.get("criteria", []):
            t, v = c.get("type"), str(c.get("value", ""))
            if t == "file":
                ok, why = (Path(root) / v).exists(), "exists" if (Path(root) / v).exists() else "missing"
            elif t == "symbol":
                ok = _symbol(root, v)
                why = "defined" if ok else "not defined"
            elif t == "test":
                ok, why = _test(root, v, results)
            elif t == "doc":
                f, _, phrase = v.partition("::")
                ok = phrase.lower() in common.read_text(Path(root) / f).lower()
                why = "mentioned" if ok else "not mentioned"
            elif t == "command":
                if not run_commands:
                    ok, why = False, "not run (use --run-commands)"
                else:
                    try:
                        r = common.run_command(v, root, timeout=300, source="user", config=config)
                        ok, why = r["code"] == 0, f"exit {r['code']}"
                    except common.CommandRefused as err:
                        ok, why = False, f"refused: {err}"
            else:
                ok, why = False, f"unknown criterion type {t}"
            crit.append({"type": t, "value": v, "met": bool(ok), "evidence": why})
        met = sum(c["met"] for c in crit)
        pct = round(100 * met / len(crit)) if crit else 0
        files = [c["value"] for c in crit if c["type"] == "file" and c["met"] and c["value"].endswith((".py", ".js", ".ts"))]
        share = _wrapper(root, files)
        kind = feat.get("kind", "native")
        actual = "wrapper" if share >= 0.15 else "native"
        rows.append({"id": feat.get("id"), "name": feat.get("name", feat.get("id")), "declared": kind,
                     "actual": actual, "incompatible": kind == "native" and actual == "wrapper",
                     "percent": pct, "status": "complete" if crit and met == len(crit) else "missing" if met == 0 else "incomplete",
                     "criteria": crit})
        met_all += met
        total_all += len(crit)
    overall = round(100 * met_all / total_all) if total_all else 0
    report = {"at": common.now(), "overall_percent": overall, "met": met_all, "criteria": total_all,
              "features": rows, "rule": "met criteria / all criteria; complete only at 100%"}
    hist = common.state_dir(root) / "parity" / "history.jsonl"
    hist.parent.mkdir(parents=True, exist_ok=True)
    with hist.open("a", encoding="utf-8") as h:
        import json
        h.write(json.dumps({"at": report["at"], "overall": overall,
                            "features": {r["id"]: r["percent"] for r in rows}}) + "\n")
    common.audit(root, "parity", "audit", overall=overall)
    return report


def history(project):
    import json
    f = common.state_dir(common.project_root(project)) / "parity" / "history.jsonl"
    if not f.exists():
        return []
    return [json.loads(ln) for ln in f.read_text(encoding="utf-8").splitlines() if ln.strip()]


def to_markdown(r):
    L = ["# Feature matrix", "", f"Generated by Thrift's Feature Parity Auditor on {r['at'][:16]} UTC.",
         f"Overall: **{r['overall_percent']}%** ({r['met']} of {r['criteria']} criteria met). Rule: {r['rule']}.", "",
         "| Feature | Status | Complete | Declared | Found | Evidence |", "|---|---|---|---|---|---|"]
    for f in r["features"]:
        ev = "<br>".join(f"{'✅' if c['met'] else '❌'} {c['type']}: `{c['value']}` ({c['evidence']})" for c in f["criteria"])
        L.append(f"| {f['name']} | {f['status']} | {f['percent']}% | {f['declared']} | {f['actual']}"
                 f"{' ⚠️' if f['incompatible'] else ''} | {ev} |")
    return "\n".join(L) + "\n"
