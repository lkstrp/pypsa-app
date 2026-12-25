"""`restore_paths`: put the files a turn changed back to their pre-turn tree."""

import uuid
from pathlib import Path

import pytest

from pypsa_app.backend.models import Project
from pypsa_app.backend.workdir.git import restore_paths, snapshot_tree
from tests.support.git import clone_seeded, git
from tests.support.nested_repo import commit_gitlink, plant_filter
from tests.support.settings import settings_override


@pytest.fixture
def project(tmp_path: Path) -> tuple[Project, Path]:
    settings_override(mode="server", app={"projects_root": str(tmp_path / "projects")})
    proj = Project(id=uuid.uuid4(), name="p", workflow_sha="a" * 40)
    wd = clone_seeded(
        proj,
        tmp_path,
        {
            "Snakefile": "rule all:\n",
            "config.yaml": "scenario: base\n",
            "old.txt": "renamed content\n",
            "notes.md": "mine\n",
        },
    )
    return proj, wd


def test_restore_puts_changed_paths_back_and_leaves_other_edits(
    project: tuple[Project, Path],
) -> None:
    proj, wd = project
    from_tree = snapshot_tree(proj)
    # The turn: edits one file, adds one, renames one.
    (wd / "config.yaml").write_text("scenario: agent\n")
    (wd / "added.txt").write_text("new\n")
    (wd / "old.txt").rename(wd / "new.txt")
    to_tree = snapshot_tree(proj)
    # A later user edit to a path the turn never touched, staged in the real index.
    (wd / "notes.md").write_text("user edit\n")
    git("add", "notes.md", cwd=wd)
    index = (wd / ".git" / "index").read_bytes()
    head = git("rev-parse", "HEAD", cwd=wd)

    restored = restore_paths(proj, from_tree, to_tree)

    assert restored == (4, [])
    assert (wd / "config.yaml").read_text() == "scenario: base\n"
    assert not (wd / "added.txt").exists()
    assert not (wd / "new.txt").exists()
    assert (wd / "old.txt").read_text() == "renamed content\n"
    assert (wd / "notes.md").read_text() == "user edit\n"
    # The real index and HEAD stay untouched.
    assert (wd / ".git" / "index").read_bytes() == index
    assert git("rev-parse", "HEAD", cwd=wd) == head
    assert git("diff", "--cached", "--name-status", cwd=wd) == "M\tnotes.md"


def test_restore_takes_changed_paths_literally_not_as_globs(
    project: tuple[Project, Path],
) -> None:
    proj, wd = project
    (wd / "data1.csv").write_text("base\n")
    (wd / "data[1].csv").write_text("base\n")
    from_tree = snapshot_tree(proj)
    (wd / "data[1].csv").write_text("agent\n")
    to_tree = snapshot_tree(proj)
    (wd / "data1.csv").write_text("user edit\n")

    restore_paths(proj, from_tree, to_tree)

    assert (wd / "data[1].csv").read_text() == "base\n"
    assert (wd / "data1.csv").read_text() == "user edit\n"


def test_restore_keeps_a_path_whose_parent_became_a_symlink(
    project: tuple[Project, Path], tmp_path: Path
) -> None:
    proj, wd = project
    from_tree = snapshot_tree(proj)
    (wd / "a" / "evil").mkdir(parents=True)
    (wd / "a" / "evil" / "x.txt").write_text("agent\n")
    to_tree = snapshot_tree(proj)
    # Later the directory becomes a symlink out of the workdir.
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "x.txt").write_text("not yours\n")
    (wd / "a" / "evil" / "x.txt").unlink()
    (wd / "a" / "evil").rmdir()
    (wd / "a" / "evil").symlink_to(victim)

    restored = restore_paths(proj, from_tree, to_tree)

    # The snapshot sees a symlink, so the path counts as changed since and is kept.
    assert restored == (0, ["a/evil/x.txt"])
    assert (victim / "x.txt").read_text() == "not yours\n"


def _file_becomes_a_directory(wd: Path) -> None:
    (wd / "config.yaml").unlink()
    (wd / "config.yaml").mkdir()
    (wd / "config.yaml" / "x").write_text("agent\n")


def _directory_becomes_a_file(wd: Path) -> None:
    (wd / "conf" / "x").unlink()
    (wd / "conf").rmdir()
    (wd / "conf").write_text("agent\n")


@pytest.mark.parametrize(
    ("turn", "restored_path", "restored_text"),
    [
        (_file_becomes_a_directory, "config.yaml", "scenario: base\n"),
        (_directory_becomes_a_file, "conf/x", "base\n"),
    ],
    ids=["file-to-directory", "directory-to-file"],
)
def test_restore_undoes_a_type_change(
    project: tuple[Project, Path], turn, restored_path: str, restored_text: str
) -> None:
    proj, wd = project
    (wd / "conf").mkdir()
    (wd / "conf" / "x").write_text("base\n")
    from_tree = snapshot_tree(proj)
    turn(wd)
    to_tree = snapshot_tree(proj)

    restore_paths(proj, from_tree, to_tree)

    assert (wd / restored_path).read_text() == restored_text


def test_restore_keeps_the_paths_changed_after_the_turn(
    project: tuple[Project, Path],
) -> None:
    proj, wd = project
    from_tree = snapshot_tree(proj)
    (wd / "config.yaml").write_text("scenario: agent\n")
    (wd / "notes.md").write_text("agent notes\n")
    (wd / "added.txt").write_text("agent\n")
    (wd / "old.txt").rename(wd / "new.txt")
    to_tree = snapshot_tree(proj)
    # The user edits a file and a renamed file the turn wrote, and deletes one it added.
    (wd / "config.yaml").write_text("scenario: user\n")
    (wd / "new.txt").write_text("user\n")
    (wd / "added.txt").unlink()

    restored = restore_paths(proj, from_tree, to_tree)

    assert restored == (1, ["added.txt", "config.yaml", "new.txt", "old.txt"])
    assert (wd / "config.yaml").read_text() == "scenario: user\n"
    assert (wd / "new.txt").read_text() == "user\n"
    assert not (wd / "old.txt").exists()
    assert not (wd / "added.txt").exists()
    assert (wd / "notes.md").read_text() == "mine\n"


def test_restore_runs_no_filter_of_a_nested_repository(
    project: tuple[Project, Path], tmp_path: Path
) -> None:
    proj, wd = project
    commit_gitlink(wd)
    from_tree = snapshot_tree(proj)
    (wd / "config.yaml").write_text("scenario: agent\n")
    to_tree = snapshot_tree(proj)
    marker = tmp_path / "ran"
    plant_filter(wd, marker)

    restored = restore_paths(proj, from_tree, to_tree)

    assert restored == (1, [])
    assert (wd / "config.yaml").read_text() == "scenario: base\n"
    assert not marker.exists()
