"""Architecture Guardian, Dependency Auditor, Regression Guardian, Feature Parity Auditor, Release Guardian."""

import json

from thrift_router.work import deps, guard, parity, regress, release, verify, brief
from work_helpers import add_multiply, git, make_repo

LIB = ("def total(items, tax):\n    s = 0\n    for i in items:\n        s += i.price * (1 + tax)\n"
       "        if s > 1000:\n            s = s - 1\n    return round(s, 2)\n\n"
       "class Cart:\n    def add(self, item):\n        return item\n")


def test_guardian_reports_api_breaks_duplicates_new_folders_and_rewrites(tmp_path):
    root = make_repo(tmp_path / "p", extra={"shop/lib.py": LIB, "shop/big.py": "x = 1\n" * 100})
    guard.snapshot(root)
    (root / "shop/lib.py").write_text(LIB.replace("def total(items, tax):", "def total(items, tax, currency):")
                                      .replace("    def add(self, item):\n        return item\n", "    pass\n"),
                                      encoding="utf-8")
    (root / "tools").mkdir()
    (root / "tools/copy.py").write_text(LIB.split("class")[0].replace("def total", "def sum_up"), encoding="utf-8")
    (root / "shop/big.py").write_text("y = 2\n" * 100, encoding="utf-8")
    kinds = {(f["kind"], f["where"].split("::")[-1]) for f in guard.check(root)["findings"]}
    assert ("api", "total") in kinds and ("api", "Cart.add") in kinds
    assert ("duplicate", "sum_up") in kinds and ("structure", "tools/") in kinds and ("rewrite", "shop/big.py") in kinds


def test_guardian_enforces_recorded_rules(tmp_path):
    rules = {"protected": ["shop/lib.py"], "no_new_dependencies": True,
             "forbid_imports": [{"in": "ui/*", "module": "shop.db"}]}
    root = make_repo(tmp_path / "p", extra={"shop/lib.py": LIB, "ui/page.py": "x = 1\n",
                                            "docs/architecture-rules.json": json.dumps(rules),
                                            "requirements.txt": "requests==2.0\n"})
    guard.snapshot(root)
    (root / "shop/lib.py").write_text(LIB + "\n# edit\n", encoding="utf-8")
    (root / "ui/page.py").write_text("from shop.db import connect\n", encoding="utf-8")
    (root / "requirements.txt").write_text("requests==2.0\nleftpad==1.0\n", encoding="utf-8")
    r = guard.check(root)
    what = " ".join(f["what"] for f in r["findings"] if f["kind"] == "rule")
    assert "protected file changed" in what and "forbid" in what and "leftpad" in what and r["ok"] is False


def test_dependency_auditor_finds_unused_undeclared_duplicates_licences_and_native_options(tmp_path):
    pyproject = ('[project]\nname = "x"\nlicense = "MIT"\ndependencies = ["requests>=2", "six", "pytest"]\n'
                 '[project.optional-dependencies]\nfast = ["orjson"]\n')
    root = make_repo(tmp_path / "p", extra={
        "pyproject.toml": pyproject, "requirements.txt": "requests==2.31\n",
        "app.py": "import requests\nimport yaml\ntry:\n    import orjson\nexcept ImportError:\n    orjson = None\n",
        "package.json": json.dumps({"license": "MIT", "dependencies": {"lodash": "^4", "gpl-lib": "1"}}),
        "node_modules/gpl-lib/package.json": json.dumps({"license": "GPL-3.0"}),
        "web.js": "const _ = require('lodash');\nimport x from 'gpl-lib';\nimport y from 'undeclared-pkg';\n"})
    r = deps.audit(root)
    assert "six" in r["unused"] and "pytest" not in r["unused"] and "orjson" not in r["unused"]
    assert "yaml" in r["undeclared"] and "undeclared-pkg" in r["undeclared"] and "orjson" not in r["undeclared"]
    dup = next(d for d in r["duplicated"] if d["name"] == "requests")
    assert dup["conflict"] and len(dup["where"]) == 2
    assert {n["name"] for n in r["native"]} >= {"requests", "six", "lodash"}
    assert any(i["name"] == "gpl-lib" and i["state"] == "conflict" for i in r["licence_issues"])
    assert r["security"] is None, "nothing goes online without --security"


def test_regression_guardian_finds_new_failures_and_restores_only_its_own_files(tmp_path):
    root = make_repo(tmp_path / "p", extra={"notes.py": "x = 1\n"})
    (root / "notes.py").write_text("x = 2  # my own unfinished change\n", encoding="utf-8")
    b = regress.baseline(root)
    assert b["code"] == 0 and len(b["tests"]) == 1
    (root / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    r = regress.compare(root)
    assert r["regressed"] and any("test_add" in t for t in r["new_failures"])
    assert r["recover"] == ["calc.py"], "your earlier change to notes.py is never offered"
    dry = regress.recover(root, ["calc.py", "notes.py"])
    assert dry["plan"][0]["action"] == "restore" and "notes.py" in dry["refused"][0]
    assert "a - b" in (root / "calc.py").read_text(encoding="utf-8"), "nothing changes without --apply"
    regress.recover(root, ["calc.py"], apply=True)
    assert "a + b" in (root / "calc.py").read_text(encoding="utf-8")
    assert "my own unfinished change" in (root / "notes.py").read_text(encoding="utf-8")
    assert regress.compare(root)["ok"]


def test_regression_guardian_sees_fixed_and_missing_tests(tmp_path):
    root = make_repo(tmp_path / "p")
    (root / "calc.py").write_text("def add(a, b):\n    return 0\n", encoding="utf-8")
    regress.baseline(root)
    (root / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    assert regress.compare(root)["fixed"]
    (root / "tests" / "test_calc.py").write_text("def test_other():\n    assert True\n", encoding="utf-8")
    r = regress.compare(root)
    assert r["missing"] and r["regressed"]


def test_parity_auditor_counts_criteria_and_never_rounds_up(tmp_path):
    feats = {"features": [
        {"id": "add", "name": "Adding", "criteria": [
            {"type": "file", "value": "calc.py"}, {"type": "symbol", "value": "calc.py::add"},
            {"type": "test", "value": "tests/test_calc.py::test_add"}, {"type": "doc", "value": "README.md::adding"}]},
        {"id": "mul", "name": "Multiplying", "criteria": [{"type": "symbol", "value": "calc.py::multiply"},
                                                          {"type": "command", "value": "python -m pytest -q"}]},
        {"id": "wrap", "name": "Wrapped", "kind": "native", "criteria": [{"type": "file", "value": "wrap.py"}]}]}
    root = make_repo(tmp_path / "p", extra={"FEATURES.json": json.dumps(feats), "README.md": "Supports adding.\n",
                                            "wrap.py": "import subprocess\nsubprocess.run(['tool'])\n"})
    r = parity.audit(root)
    by = {f["id"]: f for f in r["features"]}
    assert by["add"]["status"] == "complete" and by["add"]["percent"] == 100
    assert by["mul"]["percent"] == 0 and by["mul"]["criteria"][1]["evidence"].startswith("not run")
    assert by["wrap"]["incompatible"] and by["wrap"]["actual"] == "wrapper"
    assert r["overall_percent"] == round(100 * 5 / 7)
    add_multiply(root)
    r2 = parity.audit(root, run_commands=True)
    assert {f["id"]: f for f in r2["features"]}["mul"]["status"] == "complete"
    assert [h["overall"] for h in parity.history(root)] == [71, 100]
    assert "| Multiplying | complete | 100% |" in parity.to_markdown(r2)


def test_parity_test_criterion_uses_the_last_recorded_result(tmp_path):
    feats = {"features": [{"id": "add", "criteria": [{"type": "test", "value": "tests/test_calc.py::test_add"}]}]}
    root = make_repo(tmp_path / "p", extra={"FEATURES.json": json.dumps(feats)})
    (root / "calc.py").write_text("def add(a, b):\n    return 0\n", encoding="utf-8")
    regress.baseline(root)
    r = parity.audit(root)
    assert r["features"][0]["criteria"][0]["met"] is False and "failed" in r["features"][0]["criteria"][0]["evidence"]


def test_release_guardian_needs_every_check_and_never_calls_a_beta_production_ready(tmp_path):
    root = make_repo(tmp_path / "p", extra={
        "pyproject.toml": '[project]\nname = "x"\nversion = "1.2.0"\n', "README.md": "# x\n",
        "CHANGELOG.md": "# Changelog\n\n## 1.1.0\n- old\n"})
    r = release.check(root)
    by = {c["name"]: c for c in r["checks"]}
    assert r["verdict"] == "NOT READY" and by["docs"]["status"] == "fail" and by["tests"]["status"] == "pass"
    (root / "CHANGELOG.md").write_text("# Changelog\n\n## 1.2.0\n- new\n", encoding="utf-8")
    r = release.check(root)
    assert r["verdict"] == "UNVERIFIED", "the build was not checked, so it can't be READY"
    (root / "pyproject.toml").write_text('[project]\nname = "x"\nversion = "1.3.0b1"\n', encoding="utf-8")
    assert {c["name"]: c for c in release.check(root, run_tests=False)["checks"]}["version"]["status"] == "fail"
    (root / "CHANGELOG.md").write_text("# Changelog\n\n## 1.3.0b1\n- beta\n", encoding="utf-8")
    r = release.check(root)
    assert r["pre_release"] and not r["production_ready"]
    (root / "calc.py").write_text("def add(a, b):\n    # FIXME critical: overflow\n    return a + b\n", encoding="utf-8")
    assert {c["name"]: c for c in release.check(root)["checks"]}["critical"]["status"] == "fail"


def test_release_guardian_spots_a_version_that_was_already_tagged_and_a_failed_verification(tmp_path):
    root = make_repo(tmp_path / "p", extra={"pyproject.toml": '[project]\nname = "x"\nversion = "1.0.0"\n',
                                            "CHANGELOG.md": "## 1.0.0\n", "README.md": "x\n"})
    git(root, "tag", "v1.0.0")
    by = {c["name"]: c for c in release.check(root, run_tests=False)["checks"]}
    assert by["version"]["status"] == "fail" and "already exists" in by["version"]["evidence"]
    b = brief.build("Add a multiply function to calc.py", root)
    (root / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    assert verify.run(root, b)["status"] == "FAILED"
    by = {c["name"]: c for c in release.check(root, run_tests=False)["checks"]}
    assert by["critical"]["status"] == "fail" and "FAILED" in by["critical"]["evidence"]
    assert "Thrift does not publish" in release.to_markdown(release.check(root, run_tests=False))
