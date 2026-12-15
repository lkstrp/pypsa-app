"""Dispatching a run: its user, and the config revision it pins."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from sqlalchemy import func, select

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import ConfigRevision, Run
from pypsa_app.backend.services.runs.dispatch import RunCreateParams, dispatch_run
from tests.support.configs import add_config
from tests.support.git import git
from tests.support.study import add_backend, local_git_repo, registered_project
from tests.support.users import add_user, editor_access

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session


async def test_a_dispatched_run_carries_the_acting_user(
    db: Session, tmp_path: Path
) -> None:
    user = add_user(db)
    project = registered_project(db, user, local_git_repo(tmp_path))
    config = add_config(db, project, user)

    run = await dispatch_run(
        db,
        access=editor_access(project, user),
        backend=add_backend(db),
        params=RunCreateParams(workflow=project.path, config=config),
    )

    assert db.get(Run, run.id).user_id == user.id


async def _dispatch(db: Session, tmp_path: Path, **kwargs):
    user = add_user(db)
    project = registered_project(db, user, local_git_repo(tmp_path))
    config = add_config(db, project, user)
    access = editor_access(project, user)
    backend = add_backend(db)
    run = await dispatch_run(
        db,
        access=access,
        backend=backend,
        params=RunCreateParams(workflow=project.path, config=config, **kwargs),
    )
    return run, config, access, backend


async def test_a_run_pins_the_revision_cut_from_the_draft(
    db: Session, tmp_path: Path
) -> None:
    run, config, _, _ = await _dispatch(db, tmp_path)

    row = db.get(Run, run.id)
    revision = db.get(ConfigRevision, row.config_revision_id)
    assert revision.config_id == config.id
    assert row.configfile == config.name


async def test_a_second_run_reuses_the_unchanged_revision(
    db: Session, tmp_path: Path
) -> None:
    first, config, access, backend = await _dispatch(db, tmp_path)

    second = await dispatch_run(
        db,
        access=access,
        backend=backend,
        params=RunCreateParams(workflow=first.workflow, config=config),
    )

    assert second.config_revision_id == first.config_revision_id


async def test_an_unresolvable_config_refuses_before_the_row_exists(
    db: Session, tmp_path: Path
) -> None:
    user = add_user(db)
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo)
    config = add_config(db, project, user)
    (repo / "config" / "config.default.yaml").write_text("- not\n- a mapping\n")
    git("commit", "-aqm", "break the default", cwd=repo)
    project.workflow_sha = git("rev-parse", "HEAD", cwd=repo)
    db.commit()

    with pytest.raises(UnprocessableError):
        await dispatch_run(
            db,
            access=editor_access(project, user),
            backend=add_backend(db),
            params=RunCreateParams(workflow=project.path, config=config),
        )

    assert db.scalar(select(func.count()).select_from(Run)) == 0
