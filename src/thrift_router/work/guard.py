"""guard.py - Thrift Architecture Guardian (capability 10).

Takes a snapshot of the project's architecture (public functions and classes with their parameters, the
top-level folders and packages), then checks a change against it:

  api        a public name removed, or a required parameter added or removed (callers would break)
  duplicate  a new function whose body is the same as an existing one, or a new function with the same
             name as one in another module (probably duplicated work)
  rewrite    most of an existing file replaced at once, when a smaller change would do
  structure  a new top-level folder or package
  rule       a recorded architecture rule broken: a forbidden import, a protected file changed, or a new
             dependency when the rules say none

Rules live in the project, in docs/architecture-rules.json, so every AI is held to the same decisions:

  {"protected": ["src/app/billing.py"], "no_new_dependencies": true,
   "forbid_imports": [{"in": "src/app/ui/*", "module": "app.db"}]}

Zero model calls. Python is read with its own parser; JavaScript and TypeScript exports by pattern.
"""

import ast
import fnmatch
import hashlib
import re
from pathlib import Path

from . import common

RULES_FILE = "docs/architecture-rules.json"
# names a project uses by convention in many modules (one per module): never a sign of duplicated work
CONVENTIONAL = {"main", "run", "build", "load", "save", "check", "plan", "init", "add", "remove", "to_text",
                "to_markdown", "to_dict", "folder", "settings", "find", "compare", "available", "dumps", "loads",
                "summary", "status", "setup", "start", "stop", "write", "read", "get", "set", "update", "parse",
                "render", "report", "make", "create", "delete", "list", "show", "help", "test", "slug"}


def _py_api(text):
    out, bodies = {}, {}
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return out, bodies
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and not node.name.startswith("_"):
            if isinstance(node, ast.ClassDef):
                out[node.name] = {"kind": "class", "required": [], "params": []}
                for m in node.body:
                    if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef)) and not m.name.startswith("_"):
                        out[f"{node.name}.{m.name}"] = _sig(m)
            else:
                out[node.name] = _sig(node)
                body = ast.dump(ast.Module(body=[b for b in node.body if not (isinstance(b, ast.Expr) and
                                           isinstance(getattr(b, "value", None), ast.Constant))], type_ignores=[]))
                if len(body) > 120:
                    bodies[node.name] = hashlib.sha256(body.encode()).hexdigest()[:16]
    return out, bodies


def _sig(fn):
    a = fn.args
    pos = [x.arg for x in a.posonlyargs + a.args if x.arg not in ("self", "cls")]
    required = pos[: len(pos) - len(a.defaults)] + [k.arg for k, d in zip(a.kwonlyargs, a.kw_defaults) if d is None]
    return {"kind": "function", "params": pos + [k.arg for k in a.kwonlyargs], "required": required}


def _js_api(text):
    names = re.findall(r"(?m)^\s*export\s+(?:default\s+)?(?:async\s+)?(?:function\*?|class|const|let|var)\s+(\w+)", text)
    return {n: {"kind": "export", "params": [], "required": []} for n in names}, {}


def snapshot(project=".", save=True):
    common.require("guard")
    root = common.project_root(project)
    api, bodies = {}, {}
    for f in common.project_files(root, {".py", ".js", ".mjs", ".ts", ".tsx", ".jsx"}):
        if re.search(r"(^|/)(tests?|__tests__|examples?|docs)/|(^|/)test_|\.test\.|\.spec\.|conftest", f):
            continue
        if Path(f).name.startswith("_") and Path(f).name != "__init__.py":
            continue
        text = common.read_text(root / f)
        a, b = _py_api(text) if f.endswith(".py") else _js_api(text)
        for k, v in a.items():
            api[f"{f}::{k}"] = v
        for k, v in b.items():
            bodies[f"{f}::{k}"] = v
    tops = sorted({f.split("/")[0] for f in common.project_files(root) if "/" in f})
    _, head = common.git(["rev-parse", "HEAD"], root)
    snap = {"at": common.now(), "commit": head.strip()[:40] or None, "api": api, "bodies": bodies, "folders": tops,
            "dependencies": _declared(root)}
    if save:
        common.write_json(common.state_dir(root) / "guard" / "baseline.json", snap)
        common.audit(root, "guard", "snapshot", names=len(api))
    return snap


def _declared(root):
    from . import deps
    return sorted({d["name"] for d in deps.declared(root)})


def rules(project):
    return common.read_json(Path(project) / RULES_FILE, {}) or {}


def check(project=".", baseline=None):
    common.require("guard")
    root = common.project_root(project)
    base = baseline or common.read_json(common.state_dir(root) / "guard" / "baseline.json")
    if not base:
        raise ValueError("No architecture snapshot yet. Take one first: thrift-router work guard --snapshot")
    now = snapshot(root, save=False)
    findings = []
    for name, sig in base["api"].items():
        if name not in now["api"]:
            moved = [n for n in now["api"] if n.split("::")[1] == name.split("::")[1]]
            findings.append({"kind": "api", "severity": "high" if not moved else "medium", "where": name,
                             "what": "public name removed" + (f" (now at {moved[0]})" if moved else "")})
        elif sig["kind"] == "function" and now["api"][name]["kind"] == "function":
            new = now["api"][name]
            added = [p for p in new["required"] if p not in sig["params"]]
            gone = [p for p in sig["params"] if p not in new["params"]]
            if added or gone:
                findings.append({"kind": "api", "severity": "high", "where": name,
                                 "what": "parameters changed: " + "; ".join(
                                     ([f"new required {', '.join(added)}"] if added else []) +
                                     ([f"removed {', '.join(gone)}"] if gone else []))})
    old_bodies = {v: k for k, v in base.get("bodies", {}).items()}
    old_names = {}
    for n in base["api"]:
        old_names.setdefault(n.split("::")[1], []).append(n.split("::")[0])
    for name, h in now["bodies"].items():
        if name not in base.get("bodies", {}) and h in old_bodies and old_bodies[h] != name:
            findings.append({"kind": "duplicate", "severity": "medium", "where": name,
                             "what": f"same body as {old_bodies[h]}: reuse it instead"})
    for name in now["api"]:
        f, short = name.split("::")
        others = [o for o in old_names.get(short, []) if o != f]
        if name not in base["api"] and "." not in short and short not in CONVENTIONAL and len(others) == 1:
            findings.append({"kind": "duplicate", "severity": "low", "where": name,
                             "what": f"a function called {short} already exists in {others[0]}: check it isn't "
                                     "the same job"})
    for folder in sorted(set(now["folders"]) - set(base["folders"])):
        findings.append({"kind": "structure", "severity": "medium", "where": folder + "/",
                         "what": "new top-level folder: check it fits the existing layout"})
    if base.get("commit"):
        _, out = common.git(["diff", "--numstat", base["commit"]], root)
        for ln in out.splitlines():
            parts = ln.split("\t")
            if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
                added, deleted, f = int(parts[0]), int(parts[1]), parts[2]
                _, old = common.git(["show", f"{base['commit']}:{f}"], root)
                old_lines = old.count("\n")
                if old_lines >= 80 and deleted >= 0.6 * old_lines:
                    findings.append({"kind": "rewrite", "severity": "medium", "where": f,
                                     "what": f"{deleted} of {old_lines} lines replaced: prefer a smaller change"})
    r = rules(root)
    changed = set()
    if base.get("commit"):
        _, out = common.git(["diff", "--name-only", base["commit"]], root)
        changed = {x for x in out.splitlines() if x}
    for pat in r.get("protected", []):
        for f in changed:
            if fnmatch.fnmatch(f, pat):
                findings.append({"kind": "rule", "severity": "high", "where": f, "what": "protected file changed"})
    for rule in r.get("forbid_imports", []):
        for f in common.project_files(root, {".py", ".js", ".ts", ".tsx", ".jsx", ".mjs"}):
            if fnmatch.fnmatch(f, rule.get("in", "")):
                mod = re.escape(rule.get("module", "-"))
                if re.search(rf"(?m)^\s*(from\s+{mod}(\.|\s)|import\s+{mod}\b|.*require\(['\"]{mod}|.*from\s+['\"]{mod})",
                             common.read_text(root / f)):
                    findings.append({"kind": "rule", "severity": "high", "where": f,
                                     "what": f"imports {rule['module']}, which the rules forbid here"})
    if r.get("no_new_dependencies"):
        new_deps = sorted(set(now["dependencies"]) - set(base.get("dependencies", [])))
        if new_deps:
            findings.append({"kind": "rule", "severity": "high", "where": "dependencies",
                             "what": "new dependencies although the rules say none: " + ", ".join(new_deps)})
    order = {"high": 0, "medium": 1, "low": 2}
    findings.sort(key=lambda x: order[x["severity"]])
    common.audit(root, "guard", "check", findings=len(findings))
    return {"baseline": base.get("at"), "commit": base.get("commit"), "findings": findings,
            "ok": not any(f["severity"] == "high" for f in findings)}


def to_text(r):
    if not r["findings"]:
        return f"🏛 Architecture: no problems found against the snapshot of {r['baseline'][:16]}."
    L = [f"🏛 Architecture: {len(r['findings'])} finding(s) against the snapshot of {r['baseline'][:16]}"]
    L += [f"  [{f['severity']}] {f['kind']}: {f['where']} — {f['what']}" for f in r["findings"][:40]]
    return "\n".join(L)
