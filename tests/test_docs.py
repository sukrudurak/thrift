"""The README stays a short start, and the links between the README and the guide work."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
REPO = "https://github.com/sukrudurak/thrift/blob/main/"


def _prose(path):
    return re.sub(r"```.*?```", "", path.read_text(encoding="utf-8"), flags=re.S)


def _anchors(path):
    """Heading anchors the way GitHub builds them."""
    return {re.sub(r"[^\w\- ]", "", re.sub(r"[`*]", "", h).lower()).replace(" ", "-")
            for h in re.findall(r"^#+ (.+)$", _prose(path), re.M)}


@pytest.mark.parametrize("name", ["README.md", "docs/guide.md"])
def test_every_link_inside_the_repository_works(name):
    page = ROOT / name
    for link in re.findall(r"\]\(([^)\s]+)\)", _prose(page)):
        if link.startswith(REPO):
            target, base = link[len(REPO):], ROOT
        elif link.startswith("http"):
            continue
        else:
            assert name != "README.md", f"PyPI shows the README too, so {link} must be a full address"
            target, base = link, page.parent
        path, _, anchor = target.partition("#")
        file = (base / path) if path else page
        assert file.exists(), link
        assert not anchor or anchor in _anchors(file), link


def test_the_readme_stays_a_one_page_start():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert len(text.split()) < 700
    assert "thrift-router doctor" in text and "audit --no-measure" in text
