"""A project with no source says so at every trigger that would fill one."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import ConflictError, ErrorCode
from pypsa_app.backend.services.assistant.files import (
    fetch_project_files,
    read_project_file,
)
from pypsa_app.backend.services.projects.file_links import mint_url
from pypsa_app.backend.services.projects.files import MissingFileError
from pypsa_app.backend.services.projects.project import create_project
from pypsa_app.backend.services.projects.source import prepare_source
from pypsa_app.backend.services.projects.workdir import (
    upload_workdir_file,
    workdir_file,
    write_workdir_file,
)
from pypsa_app.backend.services.projects.workflow import workflow_state
from pypsa_app.backend.services.runs.dispatch import resolve_run_target
from pypsa_app.backend.services.study.gate import gate
from pypsa_app.backend.workdir.paths import (
    has_source,
    no_source_detail,
    not_ready_error,
)
from tests.support.git import git
from tests.support.study import add_backend, bundle_doc, fail_codes, study_of
from tests.support.users import add_user, editor_access

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, User

LOCAL = (
    "This project has no workflow source. "
    "Register a checkout of the workflow as a project to edit or run it."
)
SERVER = "This project has no workflow source. Create a project for a registered model."


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    return {"mode": "local"}


@pytest.fixture
def bare(db: Session) -> tuple[Session, User, Project]:
    """A provisioned project that was never given a source."""
    user = add_user(db)
    return db, user, create_project(db, user, None)


def test_a_provisioned_project_without_a_source_has_none(bare) -> None:
    _db, _user, project = bare

    assert has_source(project) is False
    assert no_source_detail(project) == LOCAL


def test_a_write_is_refused_with_the_detail(bare) -> None:
    db, user, project = bare

    with pytest.raises(ConflictError) as exc:
        write_workdir_file(db, editor_access(project, user), "config.yaml", "a: 1")

    assert exc.value.code == ErrorCode.WORKFLOW_NOT_READY
    assert exc.value.detail == LOCAL


def test_an_upload_is_refused_with_the_detail(bare) -> None:
    db, user, project = bare

    with pytest.raises(ConflictError) as exc:
        upload_workdir_file(db, editor_access(project, user), "a.csv", [b"x"])

    assert exc.value.detail == LOCAL


def test_a_run_is_refused_with_the_detail(bare) -> None:
    db, user, project = bare
    backend = add_backend(db)

    with pytest.raises(ConflictError) as exc:
        resolve_run_target(
            db, access=editor_access(project, user), backend_name=backend.name
        )

    assert exc.value.code == ErrorCode.WORKFLOW_NOT_READY
    assert exc.value.detail == LOCAL


def test_a_dry_run_is_refused_with_the_detail(bare) -> None:
    db, user, project = bare

    with pytest.raises(ConflictError) as exc:
        prepare_source(db, editor_access(project, user))

    assert exc.value.detail == LOCAL


def test_the_study_check_fails_instead_of_raising(bare) -> None:
    db, _user, project = bare
    study = study_of(db, project)
    study.bundle = bundle_doc()
    db.commit()

    verdict = gate(db, study, project).verdict

    assert fail_codes(verdict) == ["no-source"]
    assert [f.msg for f in verdict.findings if f.code == "no-source"] == [LOCAL]


def test_reading_an_absent_path_stays_a_404_with_the_detail(bare) -> None:
    db, _user, project = bare

    with pytest.raises(MissingFileError) as exc:
        asyncio.run(workdir_file(db, project, "Snakefile"))

    assert exc.value.status_code == 404
    assert exc.value.file_state.state == "missing"
    assert exc.value.detail == f"File not found: Snakefile. {LOCAL}"


def test_the_assistants_read_of_an_absent_path_carries_the_detail(bare) -> None:
    db, user, project = bare

    with pytest.raises(MissingFileError) as exc:
        asyncio.run(
            read_project_file(db, editor_access(project, user), "Snakefile", 10)
        )

    assert exc.value.detail == f"File not found: Snakefile. {LOCAL}"


def test_the_assistants_fetch_of_an_absent_path_carries_the_detail(bare) -> None:
    db, user, project = bare

    [fetched] = asyncio.run(
        fetch_project_files(db, editor_access(project, user), ["config"])
    )

    assert fetched.state == "missing"
    assert fetched.detail == f"not found. {LOCAL}"


def test_a_zip_link_of_an_absent_folder_carries_the_detail(bare) -> None:
    db, _user, project = bare

    with pytest.raises(MissingFileError) as exc:
        asyncio.run(
            mint_url(
                db,
                SimpleNamespace(model=project),
                "config",
                at="",
                as_="zip",
                origin="http://files.test",
                now=0.0,
            )
        )

    assert exc.value.detail == f"File not found: config. {LOCAL}"


def test_the_status_is_absent_with_the_detail(bare) -> None:
    _db, _user, project = bare

    assert workflow_state(project) == ("absent", LOCAL)


@pytest.mark.parametrize("settings_overrides", [{"mode": "server"}])
def test_a_server_project_without_a_model_names_the_registered_model(bare) -> None:
    db, user, _project = bare
    project = create_project(db, user, None, model_id=None)

    assert no_source_detail(project) == SERVER
    assert not_ready_error(project).detail == SERVER


@pytest.mark.parametrize("settings_overrides", [{"mode": "server"}])
def test_a_server_project_of_an_unpublished_model_names_the_missing_template(
    bare,
) -> None:
    _db, _user, project = bare
    project.model_id = "alpha"

    assert no_source_detail(project) == (
        "This project has no workflow source. Its model alpha had no workflow "
        "template when the project was created. Create a new project once the "
        "template is published."
    )


def test_a_registered_project_gets_no_such_message(registered_env) -> None:
    db, user, project = registered_env
    backend = add_backend(db)
    access = editor_access(project, user)
    # A run needs a commit, a ready workflow its Snakefile.
    owned = Path(project.path)
    (owned / "Snakefile").write_text("rule all:\n")
    git("add", "Snakefile", cwd=owned)
    git("commit", "-q", "-m", "workflow", cwd=owned)

    assert has_source(project) is True
    assert prepare_source(db, access) is False
    _backend, workflow = resolve_run_target(
        db, access=access, backend_name=backend.name
    )
    assert workflow == project.path
    assert workflow_state(project) == ("ready", None)
    assert not_ready_error(project).detail == "The project directory is unavailable."
    write_workdir_file(db, access, "config.yaml", "a: 1")


def test_a_registered_project_with_a_missing_directory_is_unavailable(
    registered_env,
) -> None:
    _db, _user, project = registered_env
    shutil.rmtree(project.path)

    state, error = workflow_state(project)

    assert state == "absent"
    assert error == "The project directory is unavailable."
    assert error != no_source_detail(project)


def test_an_unfilled_project_still_fills(unfilled_env) -> None:
    db, user, project = unfilled_env

    assert has_source(project) is True
    assert prepare_source(db, editor_access(project, user)) is True
    db.refresh(project)
    assert project.source_state == "filled"
