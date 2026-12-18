"""release.py - Thrift Release Guardian (capability 14).

Checks whether a version is ready to release and writes the evidence. It never publishes, tags, pushes or
deploys: at the end it prints the commands for you to run yourself once you agree.

  version     the same version in every place that states it (pyproject, the version file, package.json,
              the top CHANGELOG entry) and no git tag for it yet
  tests       the test command passes (or the Regression Guardian's latest comparison shows no regression)
  build       the package builds (only with --build; it uses your installed build tool)
  coverage    read from coverage.xml or coverage/coverage-summary.json when present
  docs        a CHANGELOG entry and a README
  critical    no TODO or FIXME marked critical, security or blocker in the code, and the last Thrift Verify
              report did not fail
  migration   when migration or schema files changed since the last tag, a migration guide or a
              CHANGELOG note says so

Verdict: READY only when every check passed (coverage may be missing for READY). A check that could not
run makes it UNVERIFIED, never READY. Production-ready needs READY, a final version number (not a, b, rc,
dev or -beta) and measured coverage of at least 70%.
"""

import re
from pathlib import Path

from . import common, verify

PRE = re.compile(r"(a|b|rc|dev|alpha|beta|pre|-)\d*", re.I)


def versions(root):
    root = Path(root)
    found = {}
    py = common.read_text(root / "pyproject.toml")
    m = re.search(r'(?m)^version\s*=\s*"([^"]+)"', py)
    if m:
        found["pyproject.toml"] = m.group(1)
    m = re.search(r'(?ms)\[tool\.hatch\.version\].*?^path\s*=\s*"([^"]+)"', py)
    if m:
        v = re.search(r"__version__\s*=\s*['\"]([^'\"]+)['\"]", common.read_text(root / m.group(1)))
        if v:
            found[m.group(1)] = v.group(1)
    pkg = common.read_json(root / "package.json", {}) or {}
    if isinstance(pkg, dict) and pkg.get("version"):
        found["package.json"] = str(pkg["version"])
    ch = common.read_text(root / "CHANGELOG.md")
    m = re.search(r"(?m)^#+\s*\[?v?(\d+\.\d+\.\d+[\w.-]*)\]?", ch)
    if m:
        found["CHANGELOG.md"] = m.group(1)
    return found


def last_tag(root):
    code, out = common.git(["describe", "--tags", "--abbrev=0"], root)
    return out.strip() if code == 0 and out.strip() else None


def notes(root, since=None):
    """Release notes from the commit messages since the last tag, grouped plainly."""
    rng = [f"{since}..HEAD"] if since else ["-n", "60"]
    _, out = common.git(["log", "--no-merges", "--format=%s", *rng], root)
    groups = {"Added": [], "Fixed": [], "Changed": []}
    for msg in out.splitlines():
        if not msg.strip():
            continue
        key = "Fixed" if re.search(r"(?i)\b(fix|bug|repair|correct)", msg) else \
            "Added" if re.search(r"(?i)\b(add|new|introduce|support|build)", msg) else "Changed"
        groups[key].append(msg.strip())
    return groups


def check(project=".", build=False, run_tests=True, config=None):
    common.require("release", config)
    root = common.project_root(project)
    checks = []

    def add(name, status, evidence):
        checks.append({"name": name, "status": status, "evidence": evidence})

    vs = versions(root)
    version = next(iter(vs.values()), None)
    if not vs:
        add("version", "unverified", "no version found")
    elif len(set(vs.values())) > 1:
        add("version", "fail", "versions differ: " + ", ".join(f"{k} {v}" for k, v in vs.items()))
    else:
        tagged = common.git(["rev-parse", "--verify", "--quiet", f"refs/tags/v{version}"], root)[0] == 0 or \
            common.git(["rev-parse", "--verify", "--quiet", f"refs/tags/{version}"], root)[0] == 0
        add("version", "fail" if tagged else "pass",
            f"{version} in {', '.join(vs)}" + (" — but a tag for it already exists" if tagged else ""))
    if run_tests:
        cmd = common.detect_test_command(root)
        if not cmd:
            add("tests", "unverified", "no test command found")
        else:
            r = common.run_command(cmd, root, timeout=3600, source="thrift", config=config)
            add("tests", "pass" if r["code"] == 0 else "fail",
                f"`{' '.join(r['argv'])}` exit {r['code']}: " + (r["tail"].strip().splitlines() or [""])[-1][:150])
    else:
        last = common.read_json(common.state_dir(root) / "regress" / "last.json")
        add("tests", "unverified" if not last else ("pass" if last.get("ok") else "fail"),
            "from the last regression comparison" if last else "tests not run (--no-tests)")
    if build:
        out = common.state_dir(root) / "release" / "dist"
        out.mkdir(parents=True, exist_ok=True)
        if (root / "pyproject.toml").exists():
            r = common.run_command(["python", "-m", "build", "--outdir", str(out)], root, timeout=1800,
                                   source="thrift", config=config)
        elif (root / "package.json").exists():
            r = common.run_command(["npm", "run", "build", "--if-present"], root, timeout=1800, source="thrift",
                                   config=config)
        else:
            r = None
        add("build", "unverified" if r is None or r["code"] is None else ("pass" if r["code"] == 0 else "fail"),
            "no build system found" if r is None else f"exit {r['code']}: {(r['tail'].splitlines() or [''])[-1][:150]}")
    else:
        add("build", "unverified", "not built (add --build)")
    cov = None
    xml = common.read_text(root / "coverage.xml", 5000)
    m = re.search(r'line-rate="([\d.]+)"', xml)
    if m:
        cov = round(float(m.group(1)) * 100, 1)
    js = common.read_json(root / "coverage" / "coverage-summary.json")
    if cov is None and isinstance(js, dict):
        cov = (js.get("total", {}).get("lines") or {}).get("pct")
    add("coverage", "pass" if cov is not None and cov >= 70 else "warn" if cov is not None else "unverified",
        f"{cov}% of lines" if cov is not None else "no coverage report found (coverage.xml)")
    ch = common.read_text(root / "CHANGELOG.md")
    has_entry = bool(version and re.search(rf"(?m)^#+.*\b{re.escape(version)}\b", ch))
    add("docs", "pass" if has_entry and (root / "README.md").exists() else "fail",
        ("CHANGELOG entry for " + version if has_entry else "no CHANGELOG entry for this version") +
        ("; README present" if (root / "README.md").exists() else "; no README"))
    critical = []
    for f in common.project_files(root, {".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".rs", ".cs", ".php", ".rb"}):
        if verify.TEST_FILE.search(f):
            continue  # tests hold example text on purpose
        for i, ln in enumerate(common.read_text(root / f).splitlines(), 1):
            if re.search(r"(#|//|/\*)\s*(TODO|FIXME)\b.*\b(critical|security|blocker)\b", ln, re.I):
                critical.append(f"{f}:{i}")
    v = verify.latest(root, 1)
    failed_verify = bool(v and v[0] and v[0]["status"] == "FAILED")
    add("critical", "fail" if critical or failed_verify else "pass",
        (f"critical notes at {', '.join(critical[:5])}" if critical else "no critical notes in the code") +
        ("; the last Thrift Verify report FAILED" if failed_verify else ""))
    tag = last_tag(root)
    if tag:
        _, changed = common.git(["diff", "--name-only", tag], root)
        mig = [f for f in changed.splitlines() if re.search(r"migrat|schema", f, re.I) and not f.endswith(".md")]
        guide = (root / "MIGRATION_GUIDE.md").exists() and "MIGRATION_GUIDE.md" in changed
        mentioned = bool(re.search(r"(?i)migrat", ch[:4000]))
        add("migration", "pass" if not mig or guide or mentioned else "fail",
            "no migration or schema files changed" if not mig else
            f"{len(mig)} migration/schema file(s) changed; " + ("documented" if guide or mentioned else
                                                               "not documented in MIGRATION_GUIDE.md or CHANGELOG"))
    else:
        add("migration", "unverified", "no earlier tag to compare with")
    fails = [c for c in checks if c["status"] == "fail"]
    unverified = [c for c in checks if c["status"] == "unverified" and c["name"] not in ("coverage",)]
    verdict = "NOT READY" if fails else "UNVERIFIED" if unverified else "READY"
    pre = bool(version and PRE.search(version.split(".")[-1]))
    report = {"at": common.now(), "version": version, "verdict": verdict, "pre_release": pre,
              # production-ready also needs measured coverage: an unmeasured suite can't vouch for it
              "production_ready": verdict == "READY" and not pre and
              next(c for c in checks if c["name"] == "coverage")["status"] == "pass",
              "checks": checks, "since_tag": tag,
              "notes": notes(root, tag),
              "next_steps": ([f"git tag v{version}", "git push --tags", "then publish with your own release process"]
                             if verdict == "READY" else [])}
    common.write_json(common.state_dir(root) / "release" / "last.json", report)
    common.audit(root, "release", verdict, version=version)
    return report


def to_markdown(r):
    icon = {"pass": "✅", "fail": "❌", "warn": "⚠️", "unverified": "❔"}
    L = [f"# Release readiness: {r['verdict']}", "",
         f"Version {r['version'] or 'unknown'}" + (" (pre-release: not production-ready by definition)" if r["pre_release"] else ""),
         f"Production-ready: {'yes' if r['production_ready'] else 'no'}", "", "| Check | Result | Evidence |",
         "|---|---|---|"]
    L += [f"| {c['name']} | {icon[c['status']]} {c['status']} | {c['evidence']} |" for c in r["checks"]]
    L += ["", f"## Release notes (since {r['since_tag'] or 'the last 60 commits'})"]
    for g, items in r["notes"].items():
        if items:
            L += ["", f"### {g}"] + [f"- {i}" for i in items[:40]]
    L += ["", "Thrift does not publish. " + ("When you are ready, run: " + "; ".join(f"`{s}`" for s in r["next_steps"])
                                             if r["next_steps"] else "Fix the checks above first.")]
    return "\n".join(L) + "\n"
