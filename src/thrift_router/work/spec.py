"""spec.py - Thrift Specification Engine (capability 3).

For bigger work: read the project's architecture first, then write a short, versioned spec with the goal,
what must be kept, the stages in build order (each with its own check), dependencies and risks. Specs live
in the project (docs/specs/<name>/v1.md, v2.md, ...) so every AI and every person reads the same plan, and a
changed plan becomes a new version with a diff instead of an overwrite.

It discourages unnecessary architectural change: it lists the existing modules the work should extend and
marks the public API that must stay compatible. Zero model calls. Idea from astra-spec-first (MIT, NOTICE).
"""

import difflib
import re
from pathlib import Path

from . import brief as brief_mod
from . import common, route

SOURCE_EXT = {".py", ".js", ".mjs", ".ts", ".tsx", ".jsx", ".php", ".rb", ".go", ".rs", ".java", ".cs", ".kt",
              ".swift"}


def architecture(project):
    """A compact map of the project: languages, main folders, entry points, tests and Python imports."""
    root = Path(project)
    files = common.project_files(root)
    src = [f for f in files if Path(f).suffix in SOURCE_EXT]
    langs = {}
    for f in src:
        langs[Path(f).suffix] = langs.get(Path(f).suffix, 0) + 1
    tests = [f for f in src if re.search(r"(^|/)(tests?|__tests__|spec)/|(^|/)test_|_test\.|\.test\.|\.spec\.", f)]
    modules = {}
    for f in src:
        if f in tests:
            continue
        lines = common.read_text(root / f).count("\n") + 1
        modules[f] = {"lines": lines}
    entry = []
    pyproject = common.read_text(root / "pyproject.toml")
    for m in re.finditer(r'(?m)^\s*([\w-]+)\s*=\s*"([\w.]+):(\w+)"', pyproject):
        entry.append(f"{m.group(1)} → {m.group(2)}:{m.group(3)}")
    pkg = common.read_json(root / "package.json", {}) or {}
    if isinstance(pkg, dict):
        for k in ("main", "module", "bin"):
            if pkg.get(k):
                entry.append(f"package.json {k}: {pkg[k] if isinstance(pkg[k], str) else ', '.join(pkg[k])}")
    importers = python_importers(root, [f for f in modules if f.endswith(".py")])
    return {"languages": dict(sorted(langs.items(), key=lambda x: -x[1])), "modules": modules, "tests": tests,
            "entry_points": entry, "importers": importers, "test_command": common.detect_test_command(root)}


def _module_name(rel):
    parts = list(Path(rel).with_suffix("").parts)
    if parts and parts[0] == "src":
        parts = parts[1:]
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def python_importers(root, py_files):
    """For each Python module, the modules that import it (absolute and relative imports)."""
    names = {_module_name(f): f for f in py_files}
    found = {f: set() for f in py_files}
    for f in py_files:
        here = _module_name(f).split(".")
        pkg = here if f.endswith("__init__.py") else here[:-1]
        for m in re.finditer(r"(?m)^\s*(?:from\s+(\.*)([\w.]*)\s+import\s+([\w*, ()]+)|import\s+([\w.]+))",
                             common.read_text(Path(root) / f)):
            dots, mod, what, plain = m.groups()
            targets = []
            if plain:
                targets.append(plain)
            else:
                base = pkg[: len(pkg) - (len(dots) - 1)] if dots else []
                full = ".".join(base + ([mod] if mod else []))
                targets.append(full)
                targets += [f"{full}.{w.strip()}" if full else w.strip() for w in re.split(r"[,()\s]+", what or "")
                            if w.strip() and w.strip() != "*"]
            for t in targets:
                if t in names and names[t] != f:
                    found[names[t]].add(f)
    return {k: sorted(v) for k, v in found.items() if v}


def stages(request, b):
    """Build order: the request's own list items or sentences, smallest first, then wiring and docs."""
    items = [ln.strip(" -*•\t") for ln in request.splitlines() if re.match(r"^\s*([-*•]|\d+[.)])\s+\S", ln)]
    if not items:
        items = [s for s in brief_mod._sentences(request) if s not in b["constraints"] + b["non_goals"]
                 and len(s.split()) >= 3][:6] or [b["goal"]]
    out = [{"n": i + 1, "what": it.rstrip("."), "check": "its own test passes, then the proof command"}
           for i, it in enumerate(items)]
    out.append({"n": len(out) + 1, "what": "Wire the pieces together and update the docs",
                "check": "the proof command passes and the docs describe the change"})
    return out


def build(request, project=".", name=None):
    common.require("spec")
    root = common.project_root(project)
    b = brief_mod.build(request, root)
    arch = architecture(root)
    touched = [f for f in b["context"]["files"] if f in arch["modules"]]
    dependants = sorted({imp for f in touched for imp in arch["importers"].get(f, [])} - set(touched))
    public = public_api(root, touched)
    risks = []
    test_text = "\n".join(common.read_text(root / t, 200_000) for t in arch["tests"][:300]) if touched else ""
    for f in touched:
        if arch["modules"][f]["lines"] > 800:
            risks.append(f"{f} is large ({arch['modules'][f]['lines']} lines): change it in small steps.")
        if len(arch["importers"].get(f, [])) >= 5:
            risks.append(f"{f} is used by {len(arch['importers'][f])} modules: a change there spreads.")
        stem = Path(f).stem
        if not re.search(rf"\b{re.escape(stem)}\b", test_text):
            risks.append(f"No test file mentions {stem}: add one before changing it.")
    if public:
        risks.append("Public names in the files above must keep working: " + ", ".join(public[:12]) + ".")
    if not arch["test_command"]:
        risks.append("No test command was found, so progress can't be checked automatically.")
    a = b["analysis"]
    spec = {"name": name or slug(b["goal"]), "goal": b["goal"], "request": request, "brief_id": b["id"],
            "tier": a["tier"], "extend": touched, "dependants": dependants, "public_api": public,
            "stages": stages(request, b), "risks": risks, "done_when": b["done_when"], "proof": b["proof"],
            "constraints": b["constraints"], "non_goals": b["non_goals"], "assumptions": b["assumptions"],
            "architecture": {"languages": arch["languages"], "entry_points": arch["entry_points"],
                             "modules": len(arch["modules"]), "tests": len(arch["tests"])}}
    text = to_markdown(spec)
    version, changed = save(root, spec["name"], text)
    spec.update(version=version, changed=changed, markdown=text, tokens=common.tokens(text))
    common.audit(root, "spec", "saved" if changed else "unchanged", name=spec["name"], version=version)
    return spec


def public_api(root, files):
    names = []
    for f in files:
        if not f.endswith(".py"):
            continue
        text = common.read_text(Path(root) / f)
        m = re.search(r"__all__\s*=\s*\[([^\]]*)\]", text)
        if m:
            names += [f"{Path(f).stem}.{n}" for n in re.findall(r"['\"](\w+)['\"]", m.group(1))]
        else:
            names += [f"{Path(f).stem}.{n}" for n in re.findall(r"(?m)^(?:def|class) ([A-Za-z]\w*)", text)]
    return names


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:48] or "spec"


def to_markdown(s):
    L = [f"# {s['goal'].rstrip('.')}", "", f"Goal: {s['goal']}", f"Size: {s['tier']} (Thrift's effort router)", ""]
    L += ["## Extend, don't rebuild"]
    L += [f"- {f}" for f in s["extend"]] or ["- (no existing file matched; check before creating a new module)"]
    L += ["- Keep the current architecture: no new top-level package, framework or dependency unless a stage "
          "below says why."]
    if s["dependants"]:
        L += ["", "## Also affected (they import the files above)"] + [f"- {f}" for f in s["dependants"][:15]]
    if s["constraints"] or s["non_goals"]:
        L += ["", "## Constraints"] + [f"- {c}" for c in s["constraints"]] + [f"- Not in scope: {n}" for n in s["non_goals"]]
    L += ["", "## Stages (build in this order; check each before the next)"]
    L += [f"{st['n']}. {st['what']}. Check: {st['check']}." for st in s["stages"]]
    L += ["", "## Done when"] + [f"- {d}" for d in s["done_when"]]
    if s["risks"]:
        L += ["", "## Risks"] + [f"- {r}" for r in s["risks"]]
    if s["assumptions"]:
        L += ["", "## Open questions (assumed for now)"] + [f"- {a}" for a in s["assumptions"]]
    arch = s["architecture"]
    L += ["", "## Architecture read before planning",
          f"- {arch['modules']} source modules, {arch['tests']} test files; languages "
          + ", ".join(f"{k} ({v})" for k, v in list(arch["languages"].items())[:5]),
          *[f"- Entry point: {e}" for e in arch["entry_points"][:5]]]
    return "\n".join(L) + "\n"


def folder(root, name):
    return Path(root) / common.settings()["spec_dir"] / name


def versions(root, name):
    d = folder(root, name)
    return sorted((int(p.stem[1:]) for p in d.glob("v*.md") if p.stem[1:].isdigit())) if d.exists() else []


def save(root, name, text):
    """A new version only when the text changed. Returns (version, changed)."""
    vs = versions(root, name)
    d = folder(root, name)
    if vs and (d / f"v{vs[-1]}.md").read_text(encoding="utf-8") == text:
        return vs[-1], False
    n = (vs[-1] + 1) if vs else 1
    d.mkdir(parents=True, exist_ok=True)
    common.paths.atomic_write_text(d / f"v{n}.md", text)
    return n, True


def diff(root, name, a=None, b=None):
    vs = versions(root, name)
    if len(vs) < 2:
        return ""
    a, b = a or vs[-2], b or vs[-1]
    d = folder(root, name)
    return "".join(difflib.unified_diff((d / f"v{a}.md").read_text(encoding="utf-8").splitlines(True),
                                        (d / f"v{b}.md").read_text(encoding="utf-8").splitlines(True),
                                        f"{name}/v{a}.md", f"{name}/v{b}.md"))


def listing(root):
    d = Path(root) / common.settings()["spec_dir"]
    return {p.name: versions(root, p.name) for p in sorted(d.iterdir()) if p.is_dir()} if d.exists() else {}


def needs_spec(request):
    return route.needs_spec(route.analyse(request))
