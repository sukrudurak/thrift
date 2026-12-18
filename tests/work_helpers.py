"""Small projects for the Thrift Work tests: a git repo with one module and one passing test."""

import subprocess
from pathlib import Path


def git(root, *args):
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8", check=True).stdout


def make_repo(root, with_tests=True, extra=None):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    git(root, "init", "-q")
    git(root, "config", "user.email", "test@example.com")
    git(root, "config", "user.name", "Test")
    git(root, "config", "commit.gpgsign", "false")
    (root / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (root / ".gitignore").write_text("__pycache__/\n.pytest_cache/\n", encoding="utf-8")
    if with_tests:
        (root / "tests").mkdir(exist_ok=True)
        (root / "tests" / "test_calc.py").write_text(
            "import sys, pathlib\nsys.path.insert(0, str(pathlib.Path(__file__).parent.parent))\n"
            "from calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n", encoding="utf-8")
        (root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    for name, text in (extra or {}).items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "init")
    return root


def add_multiply(project, with_test=True):
    project = Path(project)
    with (project / "calc.py").open("a", encoding="utf-8") as f:
        f.write("\ndef multiply(a, b):\n    return a * b\n")
    if with_test:
        with (project / "tests" / "test_calc.py").open("a", encoding="utf-8") as f:
            f.write("\ndef test_multiply():\n    from calc import multiply\n    assert multiply(2, 3) == 6\n")
    return "Added multiply."
