"""The folder rule, and copy or move, at the registration service."""

from __future__ import annotations

import json
import os
import shutil
import uuid
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import event, select

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.models import AgentSession, Project
from pypsa_app.backend.services.projects.local import (
    inspect_folder,
    register_project_dir,
)
from pypsa_app.backend.workdir.paths import project_dir
from tests.support.agent_monitors import add_session
from tests.support.folder_tree import folder_tree
from tests.support.git import git
from tests.support.study import local_git_repo
from tests.support.users import admin_user

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session


@pytest.fixture
def settings_overrides(tmp_path: Path) -> dict[str, object]:
    # Inside a checkout, so the data folder's refusal does not hang on that.
    return {
        "mode": "local",
        "app": {"data_dir": str(tmp_path / "around" / "box" / "data")},
    }


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "users" / "me"
    home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    (tmp_path / "home-link").symlink_to(home)
    (tmp_path / "around" / "box" / "data" / "inner").mkdir(parents=True, exist_ok=True)
    git("init", "-q", cwd=tmp_path / "around")
    return home


def _plain(path: Path) -> Path:
    path.mkdir(parents=True)
    (path / "notes.txt").write_text("x")
    return path


def _claim(folder: Path, project_id: str) -> None:
    (folder / ".pypsa-app").mkdir(exist_ok=True)
    (folder / ".pypsa-app" / "project.json").write_text(
        json.dumps({"project_id": project_id})
    )


def _claimed(folder: Path) -> str:
    return json.loads((folder / ".pypsa-app" / "project.json").read_text())[
        "project_id"
    ]


def _projects(db: Session) -> list[Project]:
    db.expire_all()
    return list(db.scalars(select(Project)))


def _register(db: Session, path: Path) -> Project:
    return register_project_dir(db, path, admin_user(db))


@pytest.mark.parametrize(
    "refused",
    [
        "/",
        "users/me",
        "users",
        "home-link",
        "around/box/data",
        "around/box/data/inner",
        "around/box",
        "around",
    ],
)
def test_a_folder_that_is_not_allowed_is_refused_and_stays_unchanged(
    db: Session, tmp_path: Path, refused: str
) -> None:
    folder = tmp_path / refused

    opening = inspect_folder(db, folder)

    assert (opening.kind, bool(opening.reason)) == ("refused", True)
    assert str(tmp_path) not in opening.reason
    with pytest.raises(UnprocessableError) as refusal:
        _register(db, folder)
    assert refusal.value.detail == opening.reason
    assert not (folder / ".pypsa-app").exists()
    assert _projects(db) == []


def test_the_data_folders_surroundings_ask_for_another_data_dir(
    db: Session, tmp_path: Path
) -> None:
    assert "--data-dir" in inspect_folder(db, tmp_path / "around").reason


@pytest.mark.parametrize("name", ["USERS/ME", "AROUND/BOX/DATA/INNER"])
def test_another_spelling_of_a_refused_folder_is_refused(
    db: Session, tmp_path: Path, name: str
) -> None:
    if not (tmp_path / name).exists():
        pytest.skip("case-sensitive file system")

    assert inspect_folder(db, tmp_path / name).kind == "refused"


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads everything")
def test_an_unreadable_folder_is_refused(db: Session, tmp_path: Path) -> None:
    folder = _plain(tmp_path / "locked")
    folder.chmod(0)
    try:
        assert "not readable" in inspect_folder(db, folder).reason
    finally:
        folder.chmod(0o755)


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes everything")
@pytest.mark.parametrize("locked", ["", ".pypsa-app"], ids=["folder", "app-dir"])
def test_a_folder_the_app_cannot_write_is_refused_before_anything_is_stored(
    db: Session, tmp_path: Path, locked: str
) -> None:
    folder = _plain(tmp_path / "study")
    (folder / locked).mkdir(exist_ok=True)
    (folder / locked).chmod(0o555)
    try:
        opening = inspect_folder(db, folder)
        with pytest.raises(UnprocessableError) as refusal:
            _register(db, folder)
    finally:
        (folder / locked).chmod(0o755)

    assert "not writable" in opening.reason
    assert refusal.value.detail == opening.reason
    assert str(tmp_path) not in opening.reason
    assert _projects(db) == []


def test_an_app_dir_that_is_a_file_is_refused(db: Session, tmp_path: Path) -> None:
    folder = _plain(tmp_path / "study")
    (folder / ".pypsa-app").write_text("x")

    with pytest.raises(UnprocessableError, match="not writable"):
        _register(db, folder)
    assert _projects(db) == []


def test_a_missing_folder_is_refused(db: Session, tmp_path: Path) -> None:
    assert inspect_folder(db, tmp_path / "gone").kind == "refused"
    with pytest.raises(NotFoundError):
        _register(db, tmp_path / "gone")


def test_a_copy_gets_a_new_project_and_the_original_keeps_its_own(
    db: Session, tmp_path: Path
) -> None:
    original = _plain(tmp_path / "study")
    project = _register(db, original)
    session = add_session(db, admin_user(db), project)
    copy = tmp_path / "copy"
    shutil.copytree(original, copy)

    assert inspect_folder(db, copy).kind == "plain"
    other = _register(db, copy)

    assert other.id != project.id
    assert _claimed(copy) == str(other.id)
    assert _claimed(original) == str(project.id)
    db.expire_all()
    assert db.get(Project, project.id).path == str(original)
    assert db.get(AgentSession, session.id).project_id == project.id


@pytest.mark.parametrize("original", ["gone", "reused"])
def test_a_move_keeps_the_project(db: Session, tmp_path: Path, original: str) -> None:
    old = _plain(tmp_path / "study")
    project_id = _register(db, old).id
    new = old.rename(tmp_path / "moved")
    if original == "reused":
        _plain(old)

    assert inspect_folder(db, new).kind == "known"
    project = _register(db, new)

    assert (project.id, project.path) == (project_id, str(new))
    assert len(_projects(db)) == 1


def test_a_folder_moved_to_a_known_path_keeps_its_own_project(
    db: Session, tmp_path: Path
) -> None:
    first, second = _plain(tmp_path / "model"), _plain(tmp_path / "model-new")
    first_id, second_id = _register(db, first).id, _register(db, second).id
    moved = first.rename(tmp_path / "model-old")
    second.rename(first)

    assert _register(db, first).id == second_id
    assert _claimed(first) == str(second_id)
    displaced = db.get(Project, first_id)
    assert displaced.path is not None
    assert not project_dir(displaced).exists()

    assert _register(db, moved).id == first_id
    assert displaced.path == str(moved)
    assert len(_projects(db)) == 2


def test_a_folder_moved_across_drives_to_a_known_path_keeps_its_own_project(
    db: Session, tmp_path: Path
) -> None:
    """A copy whose original is then removed, as a move between drives does."""
    first, second = _plain(tmp_path / "model"), _plain(tmp_path / "other")
    first_id, second_id = _register(db, first).id, _register(db, second).id
    shutil.rmtree(first)
    shutil.copytree(second, first)
    shutil.rmtree(second)

    assert _register(db, first).id == second_id
    assert _claimed(first) == str(second_id)
    assert not project_dir(db.get(Project, first_id)).exists()


def test_an_original_gone_counts_as_a_move(db: Session, tmp_path: Path) -> None:
    """A copy whose original is then removed, as an unmounted drive would look."""
    old = _plain(tmp_path / "study")
    project_id = _register(db, old).id
    new = tmp_path / "copy"
    shutil.copytree(old, new)
    shutil.rmtree(old)

    assert inspect_folder(db, new).kind == "known"
    assert _register(db, new).id == project_id


def test_a_copied_and_then_moved_original_are_two_projects(
    db: Session, tmp_path: Path
) -> None:
    old = _plain(tmp_path / "study")
    project_id = _register(db, old).id
    copy = tmp_path / "copy"
    shutil.copytree(old, copy)
    moved = old.rename(tmp_path / "moved")

    first, second = _register(db, copy).id, _register(db, moved).id

    assert project_id in (first, second)
    assert first != second
    assert len(_projects(db)) == 2


def test_an_unknown_id_is_kept(db: Session, tmp_path: Path) -> None:
    folder = _plain(tmp_path / "study")
    unknown = str(uuid.uuid5(uuid.NAMESPACE_URL, "unknown"))
    _claim(folder, unknown)

    assert str(_register(db, folder).id) == unknown


@pytest.mark.parametrize("content", ["{", '{"project_id": "nope"}', "[]"])
def test_a_malformed_id_counts_as_none(
    db: Session, tmp_path: Path, content: str
) -> None:
    folder = _plain(tmp_path / "study")
    (folder / ".pypsa-app").mkdir()
    (folder / ".pypsa-app" / "project.json").write_text(content)

    project = _register(db, folder)

    assert _claimed(folder) == str(project.id)


def test_a_known_path_that_lost_its_id_is_stamped_again(
    db: Session, tmp_path: Path
) -> None:
    folder = _plain(tmp_path / "study")
    project_id = _register(db, folder).id
    shutil.rmtree(folder)
    _plain(folder)

    assert _register(db, folder).id == project_id
    assert _claimed(folder) == str(project_id)
    stat = folder.stat()
    assert _projects(db)[0].folder_identity == f"{stat.st_dev}:{stat.st_ino}"


@pytest.mark.parametrize("spelling", ["link", "case"])
def test_another_spelling_opens_the_same_project(
    db: Session, tmp_path: Path, spelling: str
) -> None:
    folder = _plain(tmp_path / "study")
    project_id = _register(db, folder).id
    if spelling == "link":
        other = tmp_path / "link"
        other.symlink_to(folder)
    else:
        other = tmp_path / "STUDY"
        if not other.exists():
            pytest.skip("case-sensitive file system")
    # Without the id, only the path says which folder this is.
    shutil.rmtree(folder / ".pypsa-app")

    assert inspect_folder(db, other).kind == "known"
    assert _register(db, other).id == project_id
    assert len(_projects(db)) == 1


def _unborn(tmp_path: Path) -> Path:
    folder = _plain(tmp_path / "unborn")
    git("init", "-q", cwd=folder)
    return folder


def _worktree(tmp_path: Path) -> Path:
    git("worktree", "add", "-q", str(tmp_path / "tree"), cwd=local_git_repo(tmp_path))
    return tmp_path / "tree"


def _subfolder(tmp_path: Path) -> Path:
    return _plain(local_git_repo(tmp_path) / "sub")


@pytest.mark.parametrize(
    ("make", "kind", "nested"),
    [
        (lambda t: _plain(t / "plain"), "plain", False),
        (_unborn, "checkout", False),
        (_worktree, "checkout", False),
        (local_git_repo, "checkout", False),
        (_subfolder, "plain", True),
    ],
    ids=["plain", "unborn", "worktree", "no-origin", "subfolder"],
)
def test_each_kind_of_folder_registers_after_an_inspection_that_writes_nothing(
    db: Session, tmp_path: Path, make, kind: str, *, nested: bool
) -> None:
    folder = make(tmp_path)
    before = folder_tree(tmp_path / "repo" if nested else folder)

    opening = inspect_folder(db, folder)

    assert (opening.kind, opening.reason, opening.path) == (kind, None, folder)
    assert opening.inside_repository is nested
    assert folder_tree(tmp_path / "repo" if nested else folder) == before
    assert _projects(db) == []

    assert _register(db, folder).path == str(folder)


def test_a_subfolder_leaves_the_repository_around_it_unchanged(
    db: Session, tmp_path: Path
) -> None:
    folder = _subfolder(tmp_path)
    before = folder_tree(tmp_path / "repo" / ".git")

    _register(db, folder)

    assert folder_tree(tmp_path / "repo" / ".git") == before


def test_a_registration_that_loses_the_race_opens_the_winners_project(
    db: Session, tmp_path: Path
) -> None:
    folder = _plain(tmp_path / "study")
    owner = admin_user(db)
    winners: list[uuid.UUID] = []

    def win_first(_session: Session) -> None:
        with new_session() as other:
            winner = Project(name="study", path=str(folder))
            other.add(winner)
            other.commit()
            winners.append(winner.id)

    event.listen(db, "before_commit", win_first, once=True)

    assert register_project_dir(db, folder, owner).id == winners[0]
    assert len(_projects(db)) == 1
