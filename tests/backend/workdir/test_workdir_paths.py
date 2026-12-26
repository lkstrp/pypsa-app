"""The project root, app dir, sessions, bundle runs and the wiring around them."""

import json
import uuid
from pathlib import Path

import pytest

from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.models import Project
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.networks import upload_listing_rel
from pypsa_app.backend.workdir.paths import (
    SESSION_RUNS_DIR,
    WorkflowNotReadyError,
    app_dir,
    app_dir_file,
    create_session_dir,
    delete_project_files,
    ensure_app_dir,
    exclude_app_dir,
    project_dir,
    read_project_identity,
    session_dir,
    snapshot_marker,
    study_run_config_file,
    study_run_configfile,
    write_project_identity,
)
from runner.plugin.pypsa_app_snapshot._rules import is_excluded
from tests.support.git import mark_checkout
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


# --- study runs --------------------------------------------------------------


def test_study_run_configfile_renders_the_posix_relpath() -> None:
    sid, rid = uuid.uuid4(), uuid.uuid4()

    assert (
        study_run_configfile(sid, rid)
        == f".pypsa-app/sessions/{sid}/runs/{rid}/config.yaml"
    )


def test_study_run_config_file_creates_the_run_dir_under_the_session(
    project,
) -> None:
    sid, rid = uuid.uuid4(), uuid.uuid4()

    path = study_run_config_file(project, sid, rid)

    assert (
        path == session_dir(project, sid) / SESSION_RUNS_DIR / str(rid) / "config.yaml"
    )
    assert path.parent.is_dir()
    assert not path.exists()


def test_study_run_config_file_matches_the_configfile_relpath(project) -> None:
    sid, rid = uuid.uuid4(), uuid.uuid4()

    path = study_run_config_file(project, sid, rid)

    assert path == project_dir(project) / study_run_configfile(sid, rid)


def test_study_run_config_file_refuses_a_checkout_less_provisioned_project(
    tmp_path: Path,
) -> None:
    settings_override(app={"data_dir": str(tmp_path)})

    with pytest.raises(WorkflowNotReadyError):
        study_run_config_file(_detached(), uuid.uuid4(), uuid.uuid4())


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


def test_app_dir_file_returns_none_for_a_key_outside_the_app_dir(
    tmp_path: Path,
) -> None:
    project = Project(name="p", path=str(tmp_path))
    (tmp_path / "config.yaml").write_text("x: 1\n")

    assert app_dir_file(project, "config.yaml") is None
    assert app_dir_file(project, ".pypsa-app") is None


def test_app_dir_file_returns_the_path_of_an_app_dir_file(tmp_path: Path) -> None:
    project = Project(name="p", path=str(tmp_path))
    target = tmp_path / ".pypsa-app" / "sessions" / "s" / "config.yaml"
    target.parent.mkdir(parents=True)
    target.write_text("x: 1\n")

    assert app_dir_file(project, ".pypsa-app/sessions/s/config.yaml") == target


@pytest.mark.parametrize(
    "key", [".pypsa-app/missing.yaml", ".pypsa-app/../../secret.yaml"]
)
def test_app_dir_file_refuses_a_missing_or_escaping_key(
    tmp_path: Path, key: str
) -> None:
    workdir = tmp_path / "wd"
    (workdir / ".pypsa-app").mkdir(parents=True)
    (tmp_path / "secret.yaml").write_text("x: 1\n")
    project = Project(name="p", path=str(workdir))

    with pytest.raises(NotFoundError):
        app_dir_file(project, key)


def test_app_dir_file_refuses_a_symlink_out_of_the_app_dir(tmp_path: Path) -> None:
    workdir = tmp_path / "wd"
    (workdir / ".pypsa-app").mkdir(parents=True)
    (tmp_path / "secret.yaml").write_text("x: 1\n")
    (workdir / ".pypsa-app" / "link.yaml").symlink_to(tmp_path / "secret.yaml")
    project = Project(name="p", path=str(workdir))

    with pytest.raises(NotFoundError):
        app_dir_file(project, ".pypsa-app/link.yaml")
