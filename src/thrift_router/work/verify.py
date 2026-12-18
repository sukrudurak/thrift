"""verify.py - Thrift Verify (capability 7): evidence before "done".

Checks finished work against its brief and gives one of five statuses:

  VERIFIED               the proof command and the tests passed, every "done when" item has evidence
                         in the change, and no placeholder code was added
  PARTIALLY IMPLEMENTED  the checks pass, but placeholder code was added or some items have no evidence
  FAILED                 the proof command or the tests failed
  BLOCKED                the checks could not run (refused, missing, timed out)
  UNVERIFIED             there is nothing to check against: no proof command and no tests, or no change

It never says VERIFIED without command output to show for it. Placeholder detection reads only the lines
the change added: TODO and FIXME notes, NotImplementedError, functions whose body is only `pass`, `...`
or a constant success value, and stock phrases such as lorem ipsum in comments or strings. A line that
mentions such words on purpose can say so with the comment "thrift-verify: ignore". Zero model calls.
Idea from astra-verify-done (MIT, see NOTICE).
"""

import ast
import re
from pathlib import Path

from ..audit.scan import SKIP_DIRS as SKIP
from . import common

STATUSES = ("VERIFIED", "PARTIALLY IMPLEMENTED", "FAILED", "BLOCKED", "UNVERIFIED")
# a marker in a comment, or a stock phrase in a comment or a string: an identifier or a sentence that merely
# talks about placeholders (like this one) is not one
MARKER = re.compile(r"(#|//|/\*|<!--|^\s*\*)\s*(TODO|FIXME|XXX|HACK)\b")
PHRASE = re.compile(r"\b(not implemented( yet)?|coming soon|lorem ipsum|placeholder (text|data|value|content|"  # thrift-verify: ignore
                    r"implementation)|stub(bed)? (implementation|function|data)|dummy (data|value|implementation)|"
                    r"fake (data|implementation)|implement (this|me) later)\b", re.I)


IGNORE = "thrift-verify: ignore"  # put this on a line that mentions such words on purpose


def _is_placeholder(text):
    if IGNORE in text:
        return False
    if MARKER.search(text):
        return True
    m = PHRASE.search(text)
    if not m:
        return False
    before = text[: m.start()]
    return bool(re.search(r"(#|//|/\*|<!--)", before) or before.count('"') % 2 == 1 or before.count("'") % 2 == 1)
TEST_FILE = re.compile(r"(^|/)(tests?|__tests__|spec)/|(^|/)test_[^/]*$|_test\.\w+$|\.(test|spec)\.\w+$")
STOP = {"the", "and", "with", "that", "this", "from", "into", "should", "must", "when", "every", "have", "will",
        "passes", "pass", "works", "described", "goal", "above", "new", "failures", "command", "proof", "it's"}


def changed(project, base=None):
    """Files changed since `base` (or uncommitted changes) and the lines they added, per file."""
    root = Path(project)
    if not common.is_git(root):
        return None
    ref = base or "HEAD"
    code, names = common.git(["diff", "--name-only", ref], root)
    files = [n for n in names.splitlines() if n.strip()] if code == 0 else []
    _, untracked = common.git(["ls-files", "--others", "--exclude-standard"], root)
    files += [n for n in untracked.splitlines() if n.strip() and n not in files]
    own = tuple(common.settings()[k].strip("/") + "/" for k in ("wiki_dir", "spec_dir"))
    files = [f for f in files if not any(part in SKIP or part.startswith(".pytest") for part in f.split("/"))
             and Path(f).suffix not in (".pyc", ".pyo") and not f.startswith(own)]  # Thrift's own notes aren't evidence
    added = {}
    for f in files:
        if not (root / f).is_file():
            added[f] = []
            continue
        c, d = common.git(["diff", "-U0", ref, "--", f], root)
        if c == 0 and d.strip():
            lines, n = [], 0
            for ln in d.splitlines():
                m = re.match(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@", ln)
                if m:
                    n = int(m.group(1))
                    continue
                if ln.startswith("+") and not ln.startswith("+++"):
                    lines.append((n, ln[1:]))
                    n += 1
            added[f] = lines
        else:  # a new file: every line is added
            added[f] = list(enumerate(common.read_text(root / f).splitlines(), 1))
    return added


def placeholders(project, added):
    """Placeholder code in the added lines, and empty or fake-success functions added in Python files."""
    root = Path(project)
    found = []
    for f, lines in added.items():
        if Path(f).suffix in (".md", ".txt", ".rst", ".json") or "/fixtures/" in f:
            continue
        line_set = {n for n, _ in lines}
        fixtures = bool(TEST_FILE.search(f))  # tests write such text on purpose, as test data
        for n, text in lines:
            if not fixtures and _is_placeholder(text):
                found.append({"file": f, "line": n, "kind": "placeholder", "text": text.strip()[:120]})
        if f.endswith(".py") and (root / f).is_file():
            try:
                tree = ast.parse(common.read_text(root / f))
            except SyntaxError as err:
                found.append({"file": f, "line": err.lineno or 0, "kind": "syntax error", "text": str(err)[:120]})
                continue
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.lineno in line_set:
                    kind = _empty_kind(node)
                    if kind:
                        found.append({"file": f, "line": node.lineno, "kind": kind, "text": f"def {node.name}(...)"})
        if Path(f).suffix in (".js", ".ts", ".tsx", ".jsx", ".mjs"):
            for n, text in lines:
                if re.search(r"(function\s+\w+\s*\([^)]*\)|=>)\s*\{\s*\}\s*;?\s*$", text):
                    found.append({"file": f, "line": n, "kind": "empty function", "text": text.strip()[:120]})
    return found


def _empty_kind(fn):
    body = [b for b in fn.body if not (isinstance(b, ast.Expr) and isinstance(getattr(b, "value", None), ast.Constant)
                                       and isinstance(b.value.value, str))]
    if any(isinstance(d, ast.Name) and d.id in ("abstractmethod", "overload") or
           isinstance(d, ast.Attribute) and d.attr in ("abstractmethod", "overload") for d in fn.decorator_list):
        return None
    if not body:
        return "empty function (docstring only)"
    if len(body) != 1:
        return None
    b = body[0]
    if isinstance(b, ast.Pass) or (isinstance(b, ast.Expr) and isinstance(b.value, ast.Constant) and b.value.value is ...):
        return "empty function"
    if isinstance(b, ast.Raise) and "NotImplementedError" in ast.dump(b):
        return "not implemented"  # thrift-verify: ignore
    if isinstance(b, ast.Return) and isinstance(b.value, (ast.Constant, ast.Dict)):
        v = ast.dump(b.value)
        if re.search(r"value=True|'ok'|'success'|\"ok\"|'done'", v):
            return "returns a fixed success value"
    return None


def _stem(w):
    for end in ("ing", "ed", "es", "s"):
        if len(w) > len(end) + 3 and w.endswith(end):
            return w[: -len(end)]
    return w


ASSERTION = re.compile(r"\bassert\b|\bexpect\(|\bassert[A-Z]\w*\(|\bself\.assert|\bpytest\.raises\b|\bshould\b")


def weakened_tests(project, added, base=None):
    """Test files the change touched that now hold fewer assertions than before (or were skipped)."""
    root = Path(project)
    out = []
    for f in added:
        if not TEST_FILE.search(f):
            continue
        code, old = common.git(["show", f"{base or 'HEAD'}:{f}"], root)
        if code != 0:
            continue  # a new test file can only add checks
        new = common.read_text(root / f) if (root / f).exists() else ""
        before, after = len(ASSERTION.findall(old)), len(ASSERTION.findall(new))
        skips = len(re.findall(r"@pytest\.mark\.skip|\.skip\(|xfail|@unittest\.skip", new)) - \
            len(re.findall(r"@pytest\.mark\.skip|\.skip\(|xfail|@unittest\.skip", old))
        if after < before or skips > 0:
            out.append({"file": f, "assertions_before": before, "assertions_after": after, "new_skips": max(0, skips)})
    return out


def _keywords(text):
    return {_stem(w) for w in re.findall(r"[a-z][a-z0-9_.-]{3,}", text.lower()) if w not in STOP and _stem(w) not in STOP}


def requirement_evidence(items, added):
    """For each 'done when' item: which changed lines mention its key words (evidence, not proof)."""
    corpus = {f: " ".join(_stem(w) for w in re.findall(r"[a-z][a-z0-9_.-]*", (" ".join(t for _, t in lines) + " " + f).lower()))
              for f, lines in added.items()}
    out = []
    for item in items:
        if item.startswith("`") and "passes" in item:
            continue
        words = _keywords(item.replace("`", " "))
        hits = []
        for f, text in corpus.items():
            matched = sorted(w for w in words if re.search(rf"\b{re.escape(w)}", text))
            if words and len(matched) >= max(1, -(-len(words) // 3)):
                hits.append(f"{f} ({', '.join(matched[:4])})")
        out.append({"item": item, "evidence": hits[:4], "met": bool(hits)})
    return out


def run(project=".", brief=None, proof=None, tests=True, base=None, timeout=900, source="user", config=None):
    """Verify the work. `brief` is a brief dict (or None); `proof` a command you typed."""
    common.require("verify", config)
    root = common.project_root(project)
    b = brief or {}
    base = base or b.get("base")
    evidence, blocked = [], []
    commands = []
    proof_cmd = proof or b.get("proof")
    if proof_cmd:
        commands.append(("proof", proof_cmd, source if proof else "thrift"))
    test_cmd = common.detect_test_command(root) if tests else None
    if test_cmd and (not proof_cmd or common.split_command(proof_cmd) != test_cmd):
        commands.append(("tests", test_cmd, "thrift"))
    for label, cmd, src in commands:
        try:
            r = common.run_command(cmd, root, timeout=timeout, source=src, config=config)
        except common.CommandRefused as err:
            blocked.append(f"{label}: refused ({err})")
            continue
        r["label"] = label
        evidence.append(r)
        if r["timed_out"]:
            blocked.append(f"{label}: timed out after {timeout} s")
        elif r["code"] is None:
            blocked.append(f"{label}: could not start ({r['tail'][:120]})")
    added = changed(root, base)
    found = placeholders(root, added) if added else []
    weaker = weakened_tests(root, added, base) if added else []
    items = requirement_evidence(b.get("done_when", []), added or {})
    outside = []
    if added and b.get("context", {}).get("files"):
        allowed = set(b["context"]["files"])
        outside = [f for f in added if f not in allowed and not re.search(r"(^|/)(tests?|docs)/|\.md$", f)]
    ran = [e for e in evidence if e["code"] is not None and not e["timed_out"]]
    failed = [e for e in ran if e["code"] != 0]
    if failed:
        status = "FAILED"
    elif blocked and not ran:
        status = "BLOCKED"
    elif not ran or added == {}:
        status = "UNVERIFIED"
    elif blocked or found or weaker or any(not i["met"] for i in items):
        status = "PARTIALLY IMPLEMENTED"
    else:
        status = "VERIFIED"
    report = {"id": "v-" + common.fingerprint(root, common.now())[:10], "at": common.now(), "status": status,
              "brief_id": b.get("id"), "base": base, "commands": evidence, "blocked": blocked,
              "placeholders": found, "weakened_tests": weaker, "requirements": items, "changed_files": sorted(added or {}),
              "outside_brief": outside, "git": added is not None}
    report["why"] = _why(report)
    common.write_json(common.state_dir(root) / "verify" / f"{report['id']}.json", report)
    common.audit(root, "verify", status, id=report["id"], brief=b.get("id"))
    return report


def _why(r):
    s = r["status"]
    if s == "FAILED":
        return "A check failed: " + ", ".join(f"{e['label']} (exit {e['code']})" for e in r["commands"] if e["code"])
    if s == "BLOCKED":
        return "No check could run: " + "; ".join(r["blocked"])
    if s == "UNVERIFIED":
        if r["changed_files"] == [] and r["git"]:
            return "Nothing changed since the brief, so there is nothing to verify."
        return "There was no proof command or test to run, so nothing could be verified."
    if s == "PARTIALLY IMPLEMENTED":
        parts = []
        if r["placeholders"]:
            parts.append(f"{len(r['placeholders'])} placeholder(s) in the added code")
        miss = [i["item"] for i in r["requirements"] if not i["met"]]
        if miss:
            parts.append(f"{len(miss)} requirement(s) with no evidence in the change")
        if r["blocked"]:
            parts.append("some checks could not run")
        if r.get("weakened_tests"):
            parts.append(f"{len(r['weakened_tests'])} test file(s) lost assertions or gained skips")
        return "The checks pass, but " + " and ".join(parts) + "."
    return "Every check passed, every requirement has evidence in the change and no placeholder was added."


def latest(project, n=10):
    d = common.state_dir(common.project_root(project)) / "verify"
    files = sorted(d.glob("v-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:n] if d.exists() else []
    return [common.read_json(f) for f in files]


def to_markdown(r):
    icon = {"VERIFIED": "✅", "PARTIALLY IMPLEMENTED": "🟡", "FAILED": "❌", "BLOCKED": "⛔", "UNVERIFIED": "❔"}
    L = [f"# {icon[r['status']]} {r['status']}", "", r["why"], "", "## Checks run"]
    for e in r["commands"]:
        L += [f"- `{' '.join(e['argv'])}` → exit {e['code']} in {e['seconds']} s",
              "  ```", *["  " + ln for ln in e["tail"].splitlines()[-8:]], "  ```"]
    L += [f"- {b}" for b in r["blocked"]]
    if not r["commands"] and not r["blocked"]:
        L.append("- none")
    if r["requirements"]:
        L += ["", "## Requirements"]
        L += [f"- {'met' if i['met'] else 'no evidence'}: {i['item']}" + (f" — {'; '.join(i['evidence'])}"
                                                                           if i["evidence"] else "")
              for i in r["requirements"]]
    if r["placeholders"]:
        L += ["", "## Placeholder code added"] + [f"- {p['file']}:{p['line']} {p['kind']}: {p['text']}"
                                                  for p in r["placeholders"][:20]]
    if r.get("weakened_tests"):
        L += ["", "## Tests that got weaker (a check that was removed can't fail)"] + [
            f"- {w['file']}: {w['assertions_before']} → {w['assertions_after']} assertions"
            + (f", {w['new_skips']} new skip(s)" if w["new_skips"] else "") for w in r["weakened_tests"]]
    if r["outside_brief"]:
        L += ["", "## Changed outside the brief's files (check these were meant)"] + [f"- {f}" for f in r["outside_brief"]]
    L += ["", f"Files changed: {len(r['changed_files'])}. Not covered: anything the commands above don't exercise "
              "(for example other operating systems or a real browser)."]
    return "\n".join(L)
