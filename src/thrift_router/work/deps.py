"""deps.py - Thrift Dependency Auditor (capability 13).

Reads what the project declares (pyproject.toml, requirements*.txt, package.json) and what its code
imports, then reports:

  unused        declared but never imported (build and test tools are recognised and left alone)
  undeclared    imported but not declared (works on your machine, breaks on a fresh install)
  duplicated    declared in more than one place, or with different version rules
  size          the installed size of each package, where it is installed
  licence       each package's licence and whether it fits the project's own licence
  native        packages with a standard-library or built-in alternative

Security scanning uses an established tool when you have it and ask for it (--security): pip-audit for
Python, `npm audit` for JavaScript. Both contact their own advisory databases; nothing runs without the
flag. Zero model calls.
"""

import ast
import json
import re
import sys
from pathlib import Path

from . import common

TOOLS = re.compile(r"^(pytest.*|black|ruff|mypy|flake8.*|pylint|isort|build|hatch.*|setuptools.*|wheel|twine|"
                   r"coverage|tox|nox|pre-commit|types-.*|sphinx.*|mkdocs.*|ipython|jupyter.*|"
                   r"eslint.*|prettier|typescript|@types/.*|jest|vitest|ts-node|nodemon|webpack.*|vite|"
                   r"@vitejs/.*|rollup.*|babel.*|@babel/.*|husky|lint-staged|tsx)$", re.I)
KNOWN = {"pyyaml": "yaml", "beautifulsoup4": "bs4", "pillow": "PIL", "scikit-learn": "sklearn",
         "python-dateutil": "dateutil", "opencv-python": "cv2", "opencv-python-headless": "cv2",
         "protobuf": "google", "python-dotenv": "dotenv", "attrs": "attr", "pyjwt": "jwt", "pymysql": "pymysql",
         "psycopg2-binary": "psycopg2", "mysql-connector-python": "mysql", "google-generativeai": "google"}
NATIVE = {"requests": "urllib.request covers simple GET and POST calls",
          "six": "not needed on Python 3", "mock": "unittest.mock", "simplejson": "json",
          "pytz": "zoneinfo (Python 3.9+)", "toml": "tomllib for reading (Python 3.11+)",
          "dataclasses": "built in since Python 3.7", "enum34": "enum", "futures": "concurrent.futures",
          "typing": "built in", "pathlib2": "pathlib", "ujson": "json (unless speed is measured to matter)",
          "lodash": "modern JavaScript array and object methods", "moment": "Intl.DateTimeFormat and Date",
          "left-pad": "String.prototype.padStart", "node-fetch": "fetch (built into Node 18+)",
          "uuid": "crypto.randomUUID() in Node 19+ and browsers", "axios": "fetch for simple requests",
          "request": "fetch (request is deprecated)", "rimraf": "fs.rm(path, {recursive: true})",
          "mkdirp": "fs.mkdir(path, {recursive: true})"}
COPYLEFT = re.compile(r"\b(A?GPL|GNU General Public|Affero)\b", re.I)
WEAK = re.compile(r"\b(LGPL|MPL|EPL|Lesser General)\b", re.I)


def _norm(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def declared(project):
    root = Path(project)
    out = []
    py = common.read_text(root / "pyproject.toml")
    if py:
        try:
            import tomllib
            data = tomllib.loads(py)
        except Exception:  # Python 3.10 has no tomllib, or the file doesn't parse: read the list by pattern
            data = None
        if data:
            proj = data.get("project", {})
            for spec in proj.get("dependencies", []):
                out.append(_dep(spec, "pyproject.toml", "python", False))
            for group, specs in (proj.get("optional-dependencies") or {}).items():
                for spec in specs:
                    out.append(_dep(spec, f"pyproject.toml [{group}]", "python", True))
        else:
            m = re.search(r"(?ms)^dependencies\s*=\s*\[(.*?)\]", py)
            for spec in re.findall(r"['\"]([^'\"]+)['\"]", m.group(1) if m else ""):
                out.append(_dep(spec, "pyproject.toml", "python", False))
    for req in sorted(root.glob("requirements*.txt")):
        for ln in common.read_text(req).splitlines():
            ln = ln.split("#")[0].strip()
            if ln and not ln.startswith("-"):
                out.append(_dep(ln, req.name, "python", "dev" in req.name))
    pkg = common.read_json(root / "package.json", {}) or {}
    if isinstance(pkg, dict):
        for field, dev in (("dependencies", False), ("devDependencies", True), ("peerDependencies", False)):
            for name, ver in (pkg.get(field) or {}).items():
                out.append({"name": name, "spec": str(ver), "where": f"package.json {field}", "lang": "js", "dev": dev})
    return out


def _dep(spec, where, lang, dev):
    name = re.split(r"[<>=!~;\[ @]", spec.strip(), maxsplit=1)[0]
    return {"name": name, "spec": spec.strip(), "where": where, "lang": lang, "dev": dev}


def imports(project):
    """Top-level names imported by the project's code: {'python': {...}, 'js': {...}} with a file for each."""
    root = Path(project)
    py, js, opt = {}, {}, {}
    local = {Path(f).parts[0] for f in common.project_files(root)} | {Path(f).stem for f in common.project_files(root, {".py"})}
    src = root / "src"
    if src.is_dir():
        local |= {p.name for p in src.iterdir()}
    for f in common.project_files(root, {".py"}):
        try:
            tree = ast.parse(common.read_text(root / f))
        except SyntaxError:
            continue
        optional = set()
        for node in ast.walk(tree):  # imports guarded by try/except ImportError are optional on purpose
            if isinstance(node, ast.Try) and any(
                    h.type is None or "Error" in ast.dump(h.type) or "Exception" in ast.dump(h.type)
                    for h in node.handlers):
                for inner in node.body:
                    for sub in ast.walk(inner):
                        if isinstance(sub, (ast.Import, ast.ImportFrom)):
                            optional.add(id(sub))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module.split(".")[0]]
            for n in names:
                if n not in sys.stdlib_module_names and n not in local and n != "__future__":
                    (opt if id(node) in optional else py).setdefault(n, f)
    for f in common.project_files(root, {".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx"}):
        for m in re.finditer(r"(?:require\(\s*|from\s+|import\s*\(\s*|import\s+)['\"]([^'\"./][^'\"]*)['\"]",
                             common.read_text(root / f)):
            name = m.group(1)
            name = "/".join(name.split("/")[:2]) if name.startswith("@") else name.split("/")[0]
            if not name.startswith("node:"):
                js.setdefault(name, f)
    return {"python": py, "js": js, "python_optional": {k: v for k, v in opt.items() if k not in py}}


def _import_names(dist):
    """What a Python package is imported as: from its installed metadata, else a good guess."""
    try:
        from importlib import metadata
        mapping = metadata.packages_distributions()
        found = {mod for mod, dists in mapping.items() if any(_norm(d) == _norm(dist) for d in dists)}
        if found:
            return found
    except Exception:
        pass
    return {KNOWN.get(_norm(dist), dist.replace("-", "_").lower()), dist.replace("-", "_")}


def _installed(dist):
    """(size in bytes, licence) of an installed Python package, or (None, None)."""
    try:
        from importlib import metadata
        d = metadata.distribution(dist)
    except Exception:
        return None, None
    size = 0
    for f in d.files or []:
        try:
            size += f.locate().stat().st_size
        except OSError:
            pass
    meta = d.metadata
    lic = meta.get("License-Expression") or ""
    if not lic or len(lic) > 60:
        classifiers = [c.split("::")[-1].strip() for c in (meta.get_all("Classifier") or []) if c.startswith("License")]
        lic = ", ".join(classifiers) or (meta.get("License") or "")[:60]
    return size, lic.strip() or None


def _node(root, name):
    d = Path(root) / "node_modules" / name
    if not d.is_dir():
        return None, None
    size = sum(p.stat().st_size for p in d.rglob("*") if p.is_file())
    lic = (common.read_json(d / "package.json", {}) or {}).get("license")
    return size, lic if isinstance(lic, str) else None


def project_licence(root):
    root = Path(root)
    m = re.search(r'(?m)^license\s*=\s*(?:"([^"]+)"|\{\s*text\s*=\s*"([^"]+)")', common.read_text(root / "pyproject.toml"))
    if m:
        return m.group(1) or m.group(2)
    pkg = common.read_json(root / "package.json", {}) or {}
    if isinstance(pkg, dict) and isinstance(pkg.get("license"), str):
        return pkg["license"]
    first = common.read_text(root / "LICENSE", 2000).strip().splitlines()[:1]
    return first[0].strip() if first else None


def fits(dep_licence, project_lic):
    if not dep_licence:
        return "unknown", "no licence found: check it yourself"
    permissive_project = bool(project_lic and re.search(r"MIT|BSD|Apache|ISC|Unlicense|0BSD", project_lic, re.I))
    if COPYLEFT.search(dep_licence) and not WEAK.search(dep_licence):
        return ("conflict" if permissive_project else "ok",
                "copyleft: distributing it with a permissive project changes your obligations" if permissive_project
                else "copyleft")
    if WEAK.search(dep_licence):
        return "check", "weak copyleft: fine to use as a library, keep its notices and changes to it open"
    return "ok", ""


def audit(project=".", security=False, config=None):
    common.require("deps", config)
    root = common.project_root(project)
    decl = declared(root)
    used = imports(root)
    plic = project_licence(root)
    report = {"project_licence": plic, "packages": [], "unused": [], "undeclared": [], "duplicated": [],
              "native": [], "licence_issues": [], "security": None}
    seen = {}
    for d in decl:
        seen.setdefault((d["lang"], _norm(d["name"])), []).append(d)
    for (lang, key), items in seen.items():
        specs = sorted({i["spec"] for i in items})
        files = {i["where"].split(" ")[0] for i in items}
        if len(items) > 1 and (len(specs) > 1 or len(files) > 1):
            report["duplicated"].append({"name": items[0]["name"], "where": [i["where"] for i in items],
                                         "specs": specs, "conflict": len(specs) > 1})
    py_used = {n.lower() for n in list(used["python"]) + list(used["python_optional"])}
    declared_py_imports = set()
    for (lang, key), items in seen.items():
        d = items[0]
        if lang == "python":
            names = {n.lower() for n in _import_names(d["name"])}
            declared_py_imports |= names
            is_used = bool(names & py_used)
            size, lic = _installed(d["name"])
        else:
            is_used = d["name"] in used["js"]
            size, lic = _node(root, d["name"])
        tool = bool(TOOLS.match(d["name"]))
        state, why = fits(lic, plic)
        row = {"name": d["name"], "lang": lang, "where": [i["where"] for i in items], "used": is_used, "tool": tool,
               "size_bytes": size, "licence": lic, "licence_fit": state}
        report["packages"].append(row)
        if not is_used and not tool:
            report["unused"].append(d["name"])
        if _norm(d["name"]) in NATIVE:
            report["native"].append({"name": d["name"], "instead": NATIVE[_norm(d["name"])]})
        if state in ("conflict", "check"):
            report["licence_issues"].append({"name": d["name"], "licence": lic, "state": state, "why": why})
    report["undeclared"] = sorted(n for n in used["python"] if n.lower() not in declared_py_imports
                                  and not TOOLS.match(n)) + \
        sorted(n for n in used["js"] if not any(_norm(d["name"]) == _norm(n) for d in decl if d["lang"] == "js"))
    if security:
        report["security"] = scan(root, decl, config)
    common.audit(root, "deps", "audit", packages=len(report["packages"]), unused=len(report["unused"]))
    return report


def scan(root, decl, config=None):
    """Run the established scanners you have. Returns what each said, or why it didn't run."""
    out = {}
    if any(d["lang"] == "python" for d in decl):
        try:
            r = common.run_command(["pip-audit", "-f", "json", "--progress-spinner", "off"], root, timeout=600,
                                   source="thrift", config=config)
            if r["code"] is None:
                out["python"] = {"ran": False, "why": "pip-audit is not installed (pip install pip-audit)"}
            else:
                vulns = len(re.findall(r'"id"\s*:', r["tail"]))
                out["python"] = {"ran": True, "code": r["code"], "findings_seen": vulns, "tail": r["tail"][-800:]}
        except common.CommandRefused as err:
            out["python"] = {"ran": False, "why": str(err)}
    if any(d["lang"] == "js" for d in decl):
        r = common.run_command(["npm", "audit", "--json"], root, timeout=600, source="thrift", config=config)
        if r["code"] is None:
            out["js"] = {"ran": False, "why": "npm was not found"}
        else:
            try:
                meta = json.loads(r["tail"]).get("metadata", {}).get("vulnerabilities", {})
            except ValueError:
                meta = {}
            out["js"] = {"ran": True, "code": r["code"], "vulnerabilities": meta, "tail": r["tail"][-800:]}
    return out


def _size(n):
    if n is None:
        return "not installed"
    return f"{n / 1_000_000:.1f} MB" if n >= 1_000_000 else f"{n / 1000:.0f} kB"


def to_text(r):
    L = [f"📦 {len(r['packages'])} declared package(s) · project licence: {r['project_licence'] or 'not found'}"]
    for p in sorted(r["packages"], key=lambda x: -(x["size_bytes"] or 0)):
        flags = [] if p["used"] or p["tool"] else ["unused"]
        if p["tool"]:
            flags.append("tool")
        L.append(f"  {p['name']:<24} {_size(p['size_bytes']):>14}  {p['licence'] or 'licence unknown'}"
                 + (f"  [{', '.join(flags)}]" if flags else ""))
    if r["undeclared"]:
        L.append("  Imported but not declared: " + ", ".join(r["undeclared"]))
    for d in r["duplicated"]:
        L.append(f"  Declared twice: {d['name']} in {', '.join(d['where'])}" + (" with different rules" if d["conflict"] else ""))
    for n in r["native"]:
        L.append(f"  {n['name']}: could be replaced with {n['instead']}")
    for i in r["licence_issues"]:
        L.append(f"  Licence {i['state']}: {i['name']} ({i['licence']}): {i['why']}")
    if r["security"] is None:
        L.append("  Security: not scanned (add --security to run pip-audit or npm audit; they go online)")
    else:
        for lang, s in r["security"].items():
            L.append(f"  Security ({lang}): " + (f"exit {s['code']}" if s["ran"] else s["why"]))
    return "\n".join(L)
