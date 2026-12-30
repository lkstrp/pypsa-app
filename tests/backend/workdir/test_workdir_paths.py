"""The project root, app dir, sessions, bundle runs and the wiring around them."""

import json
import uuid
from pathlib import Path

from pypsa_app.backend.models import Project
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.networks import upload_listing_rel
from pypsa_app.backend.workdir.paths import (
    app_dir,
    create_session_dir,
    delete_project_files,
    ensure_app_dir,
    exclude_app_dir,
    has_git,
    is_checkout,
    project_dir,
    read_project_identity,
    session_dir,
    snapshot_marker,
    write_project_identity,
)
from runner.plugin.pypsa_app_snapshot._rules import is_excluded
from tests.support.git import add_worktree, git, mark_checkout
from tests.support.settings import settings_override
from tests.support.workdir import (
    put_file,
)


def _detached(**kwargs) -> Project:
    """A Project that was never persisted, enough for pure path math."""
    return Project(id=uuid.uuid4(), name="p", **kwargs)


# --- resolution -----------------------------------------------------------


def test_project_dir_is_keyed_under_projects_path(tmp_path: Path) -> None:
    settings_override(app={"data_dir": str(tmp_path)})
    project = _detached()

    path = project_dir(project)

    assert path == settings.projects_path / str(project.id)
    assert not path.exists()


def test_project_dir_is_the_registered_path_when_set(tmp_path: Path) -> None:
    project = _detached(path=str(tmp_path / "elsewhere" / "wf"))

    assert project_dir(project) == tmp_path / "elsewhere" / "wf"


def test_explicit_projects_root_wins(tmp_path: Path) -> None:
    settings_override(app={"projects_root": str(tmp_path / "proot")}, mode="server")

    assert settings.projects_path == tmp_path / "proot"


def test_ensure_app_dir_writes_the_project_identity(either) -> None:
    path = ensure_app_dir(either)

    assert path == project_dir(either) / ".pypsa-app"
    assert json.loads((path / "project.json").read_text()) == {
        "project_id": str(either.id)
    }


def test_ensure_app_dir_leaves_an_existing_identity_alone(project) -> None:
    ensure_app_dir(project)
    (app_dir(project) / "project.json").write_text('{"project_id": "kept"}')

    ensure_app_dir(project)

    assert json.loads((app_dir(project) / "project.json").read_text()) == {
        "project_id": "kept"
    }


def test_exclude_app_dir_is_idempotent(tmp_path: Path) -> None:
    mark_checkout(tmp_path)

    exclude_app_dir(tmp_path)
    exclude_app_dir(tmp_path)

    lines = (tmp_path / ".git" / "info" / "exclude").read_text().splitlines()
    assert lines.count(".pypsa-app/") == 1
    assert lines.count(".script-*") == 1
    # Anchored: a `katalog/` folder the project has further down stays tracked.
    assert lines.count("/katalog/") == 1


# --- worktrees and git ---------------------------------------------------------


def _repo(path: Path) -> Path:
    path.mkdir()
    git("init", "-b", "main", cwd=path)
    git("commit", "--allow-empty", "-m", "init", cwd=path)
    return path


def test_a_linked_worktree_is_a_checkout_only_when_followed(tmp_path: Path) -> None:
    linked = add_worktree(_repo(tmp_path / "repo"), tmp_path / "linked")

    assert is_checkout(linked, follow_gitfile=True)
    assert not is_checkout(linked)
    assert has_git(Project(id=uuid.uuid4(), name="w", path=str(linked)))


def test_a_git_file_with_a_missing_target_is_no_checkout(tmp_path: Path) -> None:
    (tmp_path / ".git").write_text("gitdir: ../gone\n")

    assert not is_checkout(tmp_path, follow_gitfile=True)


def test_a_registered_repository_without_a_commit_has_no_git(tmp_path: Path) -> None:
    git("init", "-b", "main", cwd=tmp_path)

    assert not has_git(Project(id=uuid.uuid4(), name="e", path=str(tmp_path)))


def test_exclude_lines_of_a_worktree_land_in_the_common_git_dir(
    tmp_path: Path,
) -> None:
    repo = _repo(tmp_path / "repo")
    linked = add_worktree(repo, tmp_path / "linked")

    exclude_app_dir(linked, follow_gitfile=True)

    assert ".pypsa-app/" in (repo / ".git" / "info" / "exclude").read_text()


def test_exclude_app_dir_does_nothing_without_a_checkout(tmp_path: Path) -> None:
    exclude_app_dir(tmp_path)

    assert list(tmp_path.iterdir()) == []


# --- sessions ---------------------------------------------------------------


def test_snapshot_marker_lies_under_a_path_snapshots_leave_out(
    tmp_path: Path,
) -> None:
    rel = snapshot_marker(tmp_path).relative_to(tmp_path).as_posix()
    assert rel == ".pypsa-app/state/snapshot.json"
    assert is_excluded(rel)


def test_session_dir_sits_under_the_app_dir(project) -> None:
    sid = uuid.uuid4()

    path = session_dir(project, sid)

    assert path == app_dir(project) / "sessions" / str(sid)
    assert not path.exists()


def test_create_session_dir_creates_it(either) -> None:
    sid = uuid.uuid4()

    path = create_session_dir(either, sid)

    assert path == session_dir(either, sid)
    assert path.is_dir()
    assert (app_dir(either) / "project.json").exists()


def test_create_session_dir_needs_no_checkout_for_a_provisioned_project(
    tmp_path: Path,
) -> None:
    settings_override(app={"data_dir": str(tmp_path)})
    project = _detached()

    path = create_session_dir(project, uuid.uuid4())

    assert path.is_dir()
    assert not (project_dir(project) / ".git").exists()


# --- wiring ---------------------------------------------------------------


def test_delete_project_files_leaves_a_registered_directory_in_place(
    registered,
) -> None:
    ensure_app_dir(registered)
    put_file(registered, "Snakefile")

    delete_project_files(Path(registered.path), registered=True)

    assert (Path(registered.path) / "Snakefile").exists()
    assert not (Path(registered.path) / ".pypsa-app").exists()


# --- identity ----------------------------------------------------------------


def test_read_project_identity_round_trips_write_project_identity(project) -> None:

    write_project_identity(project)

    assert read_project_identity(project_dir(project)) == project.id


def test_write_project_identity_overwrites_a_stale_id(project) -> None:
    ensure_app_dir(project)
    stale_id = uuid.uuid4()
    (app_dir(project) / "project.json").write_text(
        json.dumps({"project_id": str(stale_id)})
    )
    assert read_project_identity(project_dir(project)) == stale_id

    write_project_identity(project)

    assert read_project_identity(project_dir(project)) == project.id


def test_read_project_identity_is_none_without_a_well_formed_file(
    tmp_path: Path,
) -> None:
    assert read_project_identity(tmp_path) is None
    (tmp_path / ".pypsa-app").mkdir()
    (tmp_path / ".pypsa-app" / "project.json").write_text('{"project_id": "nope"}')
    assert read_project_identity(tmp_path) is None


def test_upload_listing_rel_is_a_name_in_the_uploads_folder() -> None:
    assert upload_listing_rel("grid.nc") == "networks/grid.nc"
