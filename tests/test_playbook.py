"""Thrift playbook (roadmap item 13): own keyword search, only matching notes, no outside services."""

import json

import pytest

from thrift_router import Thrift, playbook
from thrift_router.demo_client import DemoClient


@pytest.fixture
def book(tmp_path):
    root = playbook.init(tmp_path / "pb")
    playbook.add("ClassRoar CSV rules", "Multi-answer correct cells are quoted, like \"1,3\". Ordering questions "
                 "leave correct blank.", tags=("classroar",), root=root)
    playbook.add("Release steps", "Bump the version, wait for CI on six setups, merge, publish with the workflow.",
                 root=root)
    playbook.add("Sukru", "Teaches programming at a college; prefers British English.", kind="people", root=root)
    return root


def test_init_creates_the_folders_and_turns_it_on(book):
    assert all((book / k).is_dir() for k in playbook.KINDS)
    assert playbook.enabled()
    index = (book / "index.md").read_text()
    assert "- [ClassRoar CSV rules](notes/classroar-csv-rules.md)" in index and "#classroar" in index


def test_search_finds_only_matching_notes(book):
    found = playbook.search("How do I quote a multi-answer correct cell in a ClassRoar CSV?", book)
    assert found[0]["rel"] == "notes/classroar-csv-rules.md"
    assert all(n["rel"] != "people/sukru.md" for n in found)
    assert playbook.search("weather in Paris tomorrow", book) == []


def test_requests_get_only_the_index_and_matching_notes(book):
    t = Thrift(client=DemoClient(), demo=True)
    r = t.ask("How should a multi-answer ClassRoar CSV cell be written?", model="haiku", try_once=True)
    assert r.playbook_notes == ["notes/classroar-csv-rules.md"]
    assert "playbook: notes/classroar-csv-rules.md" in r.label
    text, used = playbook.context_for("Release steps for the next version")
    assert "--- notes/release-steps.md ---" in text and "--- people/sukru.md ---" not in text


def test_switching_it_off_or_no_match_adds_nothing(book):
    t = Thrift(client=DemoClient(), demo=True)
    assert t.ask("Weather in Paris?", model="haiku", try_once=True).playbook_notes == []
    r = t.ask("ClassRoar CSV multi-answer?", model="haiku", try_once=True, use_playbook=False)
    assert r.playbook_notes == []


def test_duplicate_titles_get_their_own_file(book):
    a = playbook.add("Release steps", "Second version.", root=book)
    assert a.name == "release-steps-2.md"


def test_html_to_markdown_keeps_headings_lists_and_drops_scripts():
    title, md = playbook.html_to_markdown(
        "<html><head><title>Guide</title><script>evil()</script></head><body><nav>menu</nav>"
        "<h2>Steps</h2><ul><li>One</li><li>Two</li></ul><p>Done &amp; dusted.</p></body></html>")
    assert title == "Guide" and "## Steps" in md and "- One" in md and "Done & dusted." in md
    assert "evil" not in md and "menu" not in md


def test_ingest_a_page_with_our_own_fetcher(book):
    page = "<html><head><title>Boundary testing</title></head><body><p>Test 17, 18, 65 and 66.</p></body></html>"
    [path] = playbook.ingest("https://example.org/boundary", root=book, fetcher=lambda url: page)
    text = path.read_text()
    assert "Test 17, 18, 65 and 66." in text and 'source: "https://example.org/boundary"' in text


def test_ingest_a_bookmarks_file(book, tmp_path):
    f = tmp_path / "bookmarks.html"
    f.write_text('<!DOCTYPE NETSCAPE-Bookmark-file-1>\n<DL><DT><A HREF="https://docs.python.org/3/">Python docs</A>'
                 '<DT><A HREF="javascript:void(0)">skip</A></DL>')
    paths_ = playbook.ingest(str(f), root=book)
    assert len(paths_) == 1 and "Bookmark: https://docs.python.org/3/" in paths_[0].read_text()


def test_only_web_addresses_are_fetched():
    with pytest.raises(ValueError):
        playbook.fetch("file:///etc/passwd")


def test_cost_estimate_full_vs_retrieved(book):
    c = playbook.cost_estimate(book)
    assert c["notes"] == 3 and c["retrieved_tokens"] <= c["full_tokens"]


def test_cli(book, capsys):
    from thrift_router import cli
    cli.main(["playbook", "add", "Fable limit", "--text", "Fable has a daily call limit.", "--tags", "models"])
    cli.main(["playbook", "find", "fable", "daily", "limit"])
    out = capsys.readouterr().out
    assert "notes/fable-limit.md" in out
    cli.main(["playbook", "status"])
    assert "4 note(s)" in capsys.readouterr().out
