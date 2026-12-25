"""The run row records the user who dispatched it."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.models import Run
from pypsa_app.backend.services.runs.dispatch import (
    RunCreateParams,
    dispatch_run,
    resolve_run_target,
)
from pypsa_app.backend.workdir.paths import project_dir
from tests.support.settings import EXEC_HOST_SETTINGS, settings_override
from tests.support.study import add_backend, local_git_repo, registered_project
from tests.support.template import downloads_fail
from tests.support.users import add_user, editor_access

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session


async def test_a_dispatched_run_carries_the_acting_user(
    db: Session, tmp_path: Path
) -> None:
    user = add_user(db)
    project = registered_project(db, user, local_git_repo(tmp_path))

    run = await dispatch_run(
        db,
        access=editor_access(project, user),
        backend=add_backend(db),
        params=RunCreateParams(workflow=project.path),
    )

    assert db.get(Run, run.id).user_id == user.id


async def test_a_dispatch_fills_an_unfilled_project(unfilled_env) -> None:
    settings_override(**EXEC_HOST_SETTINGS)
    db, user, project = unfilled_env
    backend = add_backend(db)
    access = editor_access(project, user)

    resolved, workflow = resolve_run_target(
        db, access=access, backend_name=backend.name
    )
    run = await dispatch_run(
        db,
        access=access,
        backend=resolved,
        params=RunCreateParams(workflow=workflow),
    )

    db.refresh(project)
    assert project.source_state == "filled"
    assert db.get(Run, run.id).project_id == project.id
    assert (project_dir(project) / "Snakefile").exists()


async def test_a_failing_fill_stops_the_dispatch(
    unfilled_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, user, project = unfilled_env
    backend = add_backend(db)

    with (
        downloads_fail(monkeypatch),
        pytest.raises(UnavailableError, match="could not be prepared"),
    ):
        await dispatch_run(
            db,
            access=editor_access(project, user),
            backend=backend,
            params=RunCreateParams(workflow=project.workflow_url),
        )

    db.refresh(project)
    assert project.source_state == "unfilled"
