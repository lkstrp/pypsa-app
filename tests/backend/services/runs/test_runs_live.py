"""The run guard: the live run of a project and the workdir-write refusal."""

import uuid
from datetime import datetime

import pytest

from pypsa_app.backend.errors import PublishPendingError
from pypsa_app.backend.models import Run, RunStatus
from pypsa_app.backend.services.runs.live import (
    RunInProgressError,
    current_run_id,
    live_run,
    require_workdir_writable,
)
from tests.support.settings import settings_override
from tests.support.workdir import add_live_run


def test_live_run_is_none_when_idle_or_terminal(store_env) -> None:
    db, _user, project = store_env
    assert live_run(db, project) is None

    add_live_run(db, project, RunStatus.COMPLETED)

    assert live_run(db, project) is None
    require_workdir_writable(db, project)


def test_live_run_picks_the_oldest_live_run(store_env) -> None:
    db, _user, project = store_env
    older = add_live_run(db, project, RunStatus.RUNNING)
    older.created_at = datetime(2020, 1, 1)  # noqa: DTZ001
    newer = add_live_run(db, project, RunStatus.QUEUED)
    newer.created_at = datetime(2021, 1, 1)  # noqa: DTZ001
    db.commit()

    assert live_run(db, project).id == older.id


def test_current_run_id_is_none_when_idle_or_terminal(store_env) -> None:
    db, _user, project = store_env
    assert current_run_id(db, project) is None

    add_live_run(db, project, RunStatus.COMPLETED)

    assert current_run_id(db, project) is None


def test_current_run_id_is_the_string_id_of_the_oldest_live_run(store_env) -> None:
    db, _user, project = store_env
    older = add_live_run(db, project, RunStatus.RUNNING)
    older.created_at = datetime(2020, 1, 1)  # noqa: DTZ001
    newer = add_live_run(db, project, RunStatus.QUEUED)
    newer.created_at = datetime(2021, 1, 1)  # noqa: DTZ001
    db.commit()

    assert current_run_id(db, project) == str(older.id)


def test_require_workdir_writable_refuses_while_live_and_the_detail_names_no_path(
    store_env,
) -> None:
    db, _user, project = store_env
    run = add_live_run(db, project, RunStatus.QUEUED)

    with pytest.raises(RunInProgressError) as exc:
        require_workdir_writable(db, project)

    assert exc.value.status_code == 409
    assert exc.value.body()["run_id"] == str(run.id)
    assert exc.value.detail == (
        f"run {run.id} (wf) is QUEUED on this project; workdir edits are "
        "refused until it finishes or is cancelled"
    )


def test_live_run_detail_hides_an_absolute_workflow_path(store_env) -> None:
    db, _user, project = store_env
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow="/home/me/study",
        status=RunStatus.RUNNING,
    )
    db.add(run)
    db.commit()

    with pytest.raises(RunInProgressError) as exc:
        require_workdir_writable(db, project)

    assert "/home/me" not in exc.value.detail
    assert f"run {run.id} (workflow) is RUNNING" in exc.value.detail


@pytest.mark.parametrize("published", [None, True])
def test_a_terminal_run_that_settled_or_never_proposed_does_not_block_writes(
    store_env, published
) -> None:
    db, _user, project = store_env
    run = add_live_run(db, project, RunStatus.COMPLETED)
    run.published = published
    db.commit()

    require_workdir_writable(db, project)


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_require_workdir_writable_refuses_while_a_proposal_is_pending(
    store_env,
) -> None:
    db, _user, project = store_env
    run = add_live_run(db, project, RunStatus.FAILED)
    run.published = False
    db.commit()

    with pytest.raises(PublishPendingError) as exc:
        require_workdir_writable(db, project)

    assert exc.value.status_code == 409
    assert exc.value.body()["run_id"] == str(run.id)


def test_a_pending_proposal_does_not_block_writes_with_a_bucket(
    store_env,
) -> None:
    db, _user, project = store_env
    run = add_live_run(db, project, RunStatus.COMPLETED)
    run.published = False
    db.commit()
    settings_override(mode="server")

    require_workdir_writable(db, project)
