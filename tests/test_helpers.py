"""Cheaper helpers: preview, write without overwriting, and a safe undo. Offline."""

import json

import pytest

from thrift_router.audit import helpers


@pytest.fixture
def world(tmp_path, monkeypatch):
    home = tmp_path / "home"; claude = home / ".claude"; proj = tmp_path / "proj"
    claude.mkdir(parents=True); proj.mkdir()
    (proj / "app.py").write_text("print('hi')\n")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude)); monkeypatch.setenv("HOME", str(home))
    return proj


def test_preview_changes_nothing(world):
    p = helpers.plan(world, sessions=[])
    assert [i["name"] for i in p["items"]] == ["quick-edit", "feature-work", "deep-review"]
    assert all(i["action"] == "create" for i in p["items"])
    assert not (world / ".claude").exists()
    assert "This is a preview" in helpers.to_text(p)


def test_write_creates_valid_subagents_with_their_models(world):
    written = helpers.write(helpers.plan(world, sessions=[]))
    assert len(written) == 3
    quick = (world / ".claude" / "agents" / "quick-edit.md").read_text()
    assert quick.startswith("---\nname: quick-edit\n") and "\nmodel: haiku\n" in quick
    review = (world / ".claude" / "agents" / "deep-review.md").read_text()
    assert "\nmodel: opus\n" in review and "\ntools: Read, Grep, Glob\n" in review   # read-only: no Bash
    feature = (world / ".claude" / "agents" / "feature-work.md").read_text()
    assert "\nmodel: sonnet\n" in feature and "\ntools:" not in feature                  # all tools


def test_existing_files_are_never_overwritten(world):
    folder = world / ".claude" / "agents"; folder.mkdir(parents=True)
    (folder / "quick-edit.md").write_text("mine")
    p = helpers.plan(world, sessions=[])
    assert p["items"][0]["action"].startswith("skip")
    written = helpers.write(p)
    assert (folder / "quick-edit.md").read_text() == "mine" and len(written) == 2


def test_remove_deletes_only_unchanged_files_thrift_wrote(world):
    helpers.write(helpers.plan(world, sessions=[]))
    folder = world / ".claude" / "agents"
    (folder / "deep-review.md").write_text((folder / "deep-review.md").read_text() + "\nMy own rule.\n")
    (folder / "other.md").write_text("someone else's agent")
    removed, kept = helpers.remove(world)
    from pathlib import Path
    assert sorted(Path(f).name for f in removed) == ["feature-work.md", "quick-edit.md"]
    assert kept and (folder / "deep-review.md").exists() and (folder / "other.md").exists()
    assert list(json.loads((folder / helpers.MANIFEST).read_text())) == ["deep-review.md"]


def test_user_scope_uses_the_configured_claude_folder(world):
    p = helpers.plan(world, scope="user", sessions=[])
    from pathlib import Path
    assert Path(p["folder"]) == world.parent / "home" / ".claude" / "agents"


def test_evidence_is_counts_only(world, tmp_path):
    from collections import Counter
    s = {"tools": Counter({"Edit": 7, "Read": 3}), "commands": Counter()}
    text = helpers.to_text(helpers.plan(world, sessions=[s]))
    assert "7 file edits, 0 hand-offs" in text and "%" not in text


def test_cli_preview_and_write(world, capsys):
    from thrift_router import cli
    cli.main(["helpers", str(world)])
    assert "preview" in capsys.readouterr().out and not (world / ".claude").exists()
    cli.main(["helpers", str(world), "--write"])
    assert (world / ".claude" / "agents" / "quick-edit.md").exists()
    cli.main(["helpers", str(world), "--remove"])
    assert not (world / ".claude" / "agents" / "quick-edit.md").exists()



def test_frontmatter_is_valid_yaml(world):
    yaml = pytest.importorskip("yaml")
    helpers.write(helpers.plan(world, sessions=[]))
    for f in (world / ".claude" / "agents").glob("*.md"):
        meta = yaml.safe_load(f.read_text().split("---")[1])
        assert set(meta) >= {"name", "description", "model"} and ":" not in meta["name"]
        assert meta["description"].startswith("Use for")



def test_a_manifest_entry_can_never_point_outside_the_helpers(world):
    folder = world / ".claude" / "agents"; folder.mkdir(parents=True)
    victim = world / "notes.txt"; victim.write_text("keep me")
    (folder / helpers.MANIFEST).write_text(json.dumps({"../../notes.txt": helpers._hash("keep me")}))
    helpers.remove(world)
    assert victim.exists()


def test_user_install_ignores_project_agents(world):
    helpers.write(helpers.plan(world, sessions=[]))                     # project helpers first
    p = helpers.plan(world, scope="user", sessions=[])
    assert all(i["action"] == "create" for i in p["items"])


def test_a_file_made_meanwhile_is_skipped_and_the_rest_can_still_be_undone(world, monkeypatch):
    p = helpers.plan(world, sessions=[])
    (world / ".claude" / "agents").mkdir(parents=True)
    real_open = type(world).open

    def racing_open(self, mode="r", *a, **k):
        if self.name == "feature-work.md" and mode == "x":
            raise FileExistsError(self)
        return real_open(self, mode, *a, **k)
    monkeypatch.setattr(type(world), "open", racing_open)
    written = helpers.write(p)
    assert len(written) == 2
    monkeypatch.undo()
    removed, _ = helpers.remove(world)
    assert len(removed) == 2


def test_undo_command_keeps_scope_and_project(world):
    assert helpers.undo_command(helpers.plan(world, scope="user", sessions=[])).endswith("--remove --user")
    assert str(world) in helpers.undo_command(helpers.plan(world, sessions=[]))
