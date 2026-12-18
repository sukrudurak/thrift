"""regress.py - Thrift Regression Guardian (capability 12).

Records a baseline of the test suite (every test's result and time, the commit and which files you had
already changed), then compares a later run with it:

  new failures   passed in the baseline, fail now (the change broke them)
  fixed          failed in the baseline, pass now
  missing        tests that existed in the baseline and are gone (deleted or renamed)
  slower         at least 50% and half a second slower than in the baseline
  integration    new failures in tests whose name says integration, e2e or end-to-end

For pytest it reads a JUnit report, so every test is seen by name; for other runners it compares the
exit code and the summary counts. Recovery is offered, never forced: it lists the files changed since the
baseline that you had not already changed, and restores only the files you name with --apply. Your own
earlier changes are never touched. Zero model calls.
"""

import re
import xml.etree.ElementTree as ET
from pathlib import Path

from . import common


def _junit(path):
    out = {}
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError):
        return None
    for case in root.iter("testcase"):
        name = f"{case.get('classname', '')}::{case.get('name', '')}"
        state = "passed"
        for child in case:
            if child.tag in ("failure", "error"):
                state = "failed"
            elif child.tag == "skipped":
                state = "skipped"
        out[name] = {"state": state, "seconds": float(case.get("time") or 0)}
    return out


def _counts(tail):
    out = {}
    for n, word in re.findall(r"(\d+) (passed|failed|errors?|skipped|xfailed|xpassed)", tail):
        out[word.rstrip("s") if word.startswith("error") else word] = int(n)
    m = re.search(r"Tests:\s+(.*)", tail)  # jest
    if m:
        for n, word in re.findall(r"(\d+) (passed|failed|skipped)", m.group(1)):
            out[word] = int(n)
    return out


def run_suite(project, cmd=None, config=None, timeout=3600):
    root = common.project_root(project)
    argv = list(common.split_command(cmd)) if cmd else common.detect_test_command(root)
    if not argv:
        raise ValueError("No test command was found. Give one with --cmd.")
    source = "user" if cmd else "thrift"
    xml = common.state_dir(root) / "regress" / "junit.xml"
    xml.parent.mkdir(parents=True, exist_ok=True)
    if xml.exists():
        xml.unlink()
    pytest = "pytest" in argv or any(a.endswith("pytest") for a in argv)
    if pytest:
        argv = argv + [f"--junitxml={xml}", "-p", "no:cacheprovider"]
    r = common.run_command(argv, root, timeout=timeout, source=source, config=config)
    tests = _junit(xml) if pytest and xml.exists() else None
    _, head = common.git(["rev-parse", "HEAD"], root)
    _, status = common.git(["status", "--porcelain"], root)
    return {"at": common.now(), "commit": head.strip()[:40] or None, "argv": r["argv"], "code": r["code"],
            "seconds": r["seconds"], "timed_out": r["timed_out"], "counts": _counts(r["tail"]), "tests": tests,
            "tail": r["tail"][-1500:], "dirty": sorted({ln[3:].strip() for ln in status.splitlines() if len(ln) > 3})}


def baseline(project=".", cmd=None, config=None):
    common.require("regress", config)
    root = common.project_root(project)
    b = run_suite(root, cmd, config)
    b["cmd"] = cmd
    common.write_json(common.state_dir(root) / "regress" / "baseline.json", b)
    common.audit(root, "regress", "baseline", code=b["code"], tests=len(b["tests"] or {}))
    return b


def compare(project=".", config=None, after=None):
    common.require("regress", config)
    root = common.project_root(project)
    base = common.read_json(common.state_dir(root) / "regress" / "baseline.json")
    if not base:
        raise ValueError("No baseline yet. Record one first: thrift-router work regress --baseline")
    now = after or run_suite(root, base.get("cmd"), config)
    res = {"baseline_at": base["at"], "baseline_commit": base["commit"], "now_commit": now["commit"],
           "code_before": base["code"], "code_after": now["code"], "seconds_before": base["seconds"],
           "seconds_after": now["seconds"], "new_failures": [], "fixed": [], "missing": [], "slower": [],
           "integration": [], "counts_before": base["counts"], "counts_after": now["counts"]}
    if base.get("tests") is not None and now.get("tests") is not None:
        for name, b in base["tests"].items():
            a = now["tests"].get(name)
            if a is None:
                res["missing"].append(name)
                continue
            if b["state"] == "passed" and a["state"] == "failed":
                res["new_failures"].append(name)
            elif b["state"] == "failed" and a["state"] == "passed":
                res["fixed"].append(name)
            if a["seconds"] >= b["seconds"] * 1.5 and a["seconds"] - b["seconds"] >= 0.5:
                res["slower"].append({"test": name, "before": b["seconds"], "after": a["seconds"]})
        res["new_tests"] = sorted(set(now["tests"]) - set(base["tests"]))
    else:
        before, after_c = base["counts"].get("failed", 0), now["counts"].get("failed", 0)
        if (base["code"] == 0 and now["code"] != 0) or after_c > before:
            res["new_failures"].append(f"{after_c - before} more failing test(s) (per-test names need pytest)")
    res["integration"] = [t for t in res["new_failures"] if re.search(r"integration|e2e|end.to.end", t, re.I)]
    res["ok"] = not res["new_failures"] and not res["missing"] and now["code"] == 0
    res["regressed"] = bool(res["new_failures"] or res["missing"] or (base["code"] == 0 and now["code"] != 0))
    res["recover"] = recovery_candidates(root, base) if res["regressed"] else []
    common.write_json(common.state_dir(root) / "regress" / "last.json", {**res, "tail": now["tail"]})
    common.audit(root, "regress", "compare", new_failures=len(res["new_failures"]), ok=res["ok"])
    return res


def recovery_candidates(root, base):
    """Files changed since the baseline that you had not already changed when it was recorded."""
    if not base.get("commit"):
        return []
    _, out = common.git(["diff", "--name-only", base["commit"]], root)
    _, untracked = common.git(["ls-files", "--others", "--exclude-standard"], root)
    files = set(out.splitlines()) | set(untracked.splitlines())
    return sorted(f for f in files if f and f not in set(base.get("dirty", [])))


def recover(project, files, apply=False):
    """Restore the named files to the baseline commit. Without apply it only says what would happen."""
    root = common.project_root(project)
    base = common.read_json(common.state_dir(root) / "regress" / "baseline.json")
    if not base or not base.get("commit"):
        raise ValueError("No baseline commit to restore from.")
    allowed = set(recovery_candidates(root, base))
    plan, refused = [], []
    for f in files:
        if f not in allowed:
            refused.append(f"{f}: not changed since the baseline, or you had already changed it then")
            continue
        exists_then = common.git(["cat-file", "-e", f"{base['commit']}:{f}"], root)[0] == 0
        plan.append({"file": f, "action": "restore" if exists_then else "leave (new since the baseline: delete it "
                                                                         "yourself if you want)"})
    if apply:
        for p in plan:
            if p["action"] == "restore":
                code, out = common.git(["checkout", base["commit"], "--", p["file"]], root)
                p["done"] = code == 0
        common.audit(root, "regress", "recovered", files=[p["file"] for p in plan if p.get("done")])
    return {"plan": plan, "refused": refused, "applied": apply}


def to_text(r):
    L = [f"🧪 Regression check against the baseline of {r['baseline_at'][:16]}: "
         + ("no regressions" if not r["regressed"] else "REGRESSED"),
         f"   exit {r['code_before']} → {r['code_after']}, {r['seconds_before']} s → {r['seconds_after']} s"]
    for label in ("new_failures", "missing", "integration", "fixed"):
        if r[label]:
            L.append(f"   {label.replace('_', ' ')}: " + ", ".join(r[label][:10]))
    for s in r["slower"][:5]:
        L.append(f"   slower: {s['test']} {s['before']:.2f} s → {s['after']:.2f} s")
    if r["recover"]:
        L.append("   could be restored to the baseline: " + ", ".join(r["recover"][:10]) +
                 " (thrift-router work regress --recover FILE ... --apply)")
    return "\n".join(L)
