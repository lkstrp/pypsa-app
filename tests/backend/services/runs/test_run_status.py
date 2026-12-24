"""Unit tests for the run status writes in services/runs/status.py.

``transition`` is the one guarded writer of a run row and closes the run's open job on a
terminal write. ``apply_backend_status`` folds the backend's job state onto the row
without writing a terminal.
"""

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.database import db_now, new_session
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import Job, Project, Run, RunStatus
from pypsa_app.backend.services.runs.budget import cancel_for_budget
from pypsa_app.backend.services.runs.status import (
    REASON_BUDGET,
    TERMINAL_STATUSES,
    apply_backend_status,
    transition,
)
from runner._models import JobStatusResponse
from tests.support.jobs import assert_no_archive_log, assert_one_archive_log
from tests.support.study import study_of
from tests.support.users import add_user


@pytest.fixture
def db(engine_db: Session) -> Session:
    """The migrated session, parametrised over sqlite and postgres."""
    return engine_db


# --- TERMINAL_STATUSES -------------------------------------------------------


def test_terminal_statuses_are_exactly_the_coarse_terminal_members() -> None:
    assert TERMINAL_STATUSES == {
        RunStatus.COMPLETED,
        RunStatus.FAILED,
        RunStatus.CANCELLED,
        RunStatus.CRASHED,
    }


def test_terminal_statuses_exclude_the_non_terminal_members() -> None:
    assert RunStatus.QUEUED not in TERMINAL_STATUSES
    assert RunStatus.RUNNING not in TERMINAL_STATUSES


# --- apply_backend_status ---------------------------------------------------


def _run(db: Session, status: RunStatus, **kwargs: object) -> Run:
    """A committed Run row (with its project) on the test database."""
    project = Project(name=f"p-{uuid.uuid4().hex[:8]}", workflow_sha="sha1")
    db.add(project)
    db.commit()
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow="w",
        status=status,
        **kwargs,
    )
    db.add(run)
    db.commit()
    return run


def _study_linked_run(db: Session, status: RunStatus) -> Run:
    """A committed Run linked to a study."""
    run = _run(db, status)
    run.study_id = study_of(db, run.project).id
    db.commit()
    return run


def _reload(run_id: uuid.UUID) -> Run:
    """The row as another session sees it, committed state only."""
    with new_session() as other:
        row = other.get(Run, run_id)
        assert row is not None
        other.expunge(row)
        return row


def _cancel_elsewhere(run_id: uuid.UUID, reason: str) -> None:
    with new_session() as other:
        row = other.get(Run, run_id)
        assert row is not None
        row.status = RunStatus.CANCELLED
        row.status_reason = reason
        other.commit()


def test_running_report_moves_queued_and_sets_started_at_once(db: Session) -> None:
    run = _run(db, RunStatus.QUEUED)

    apply_backend_status(db, run, JobStatusResponse(job_id="x", state="running"))
    db.commit()

    row = _reload(run.id)
    assert row.status is RunStatus.RUNNING
    assert row.started_at is not None
    first = row.started_at

    apply_backend_status(db, run, JobStatusResponse(job_id="x", state="running"))
    db.commit()

    assert _reload(run.id).started_at == first


def test_direct_terminal_transition_leaves_started_at_null(db: Session) -> None:
    run = _run(db, RunStatus.QUEUED)

    won = transition(db, run.id, RunStatus.CANCELLED)
    db.commit()

    assert won is True
    row = _reload(run.id)
    assert row.status is RunStatus.CANCELLED
    assert row.started_at is None


def test_only_from_narrows_the_terminal_guard(db: Session) -> None:
    run = _run(db, RunStatus.RUNNING)

    lost = transition(db, run.id, RunStatus.FAILED, only_from=RunStatus.QUEUED)
    db.commit()

    assert lost is False
    assert _reload(run.id).status is RunStatus.RUNNING

    won = transition(db, run.id, RunStatus.FAILED, only_from=RunStatus.RUNNING)
    db.commit()

    assert won is True
    assert _reload(run.id).status is RunStatus.FAILED


def test_running_report_loses_to_a_concurrent_cancel(db: Session) -> None:
    run = _run(db, RunStatus.QUEUED)
    _cancel_elsewhere(run.id, "cancelled by user")

    apply_backend_status(db, run, JobStatusResponse(job_id="x", state="running"))
    db.commit()

    row = _reload(run.id)
    assert row.status is RunStatus.CANCELLED
    assert run.status is RunStatus.CANCELLED


def test_git_sha_and_dirty_are_copied_but_the_project_pin_stays(db: Session) -> None:
    run = _run(db, RunStatus.RUNNING)

    apply_backend_status(
        db,
        run,
        JobStatusResponse(
            job_id="x", state="running", git_sha="abc123", git_dirty=True
        ),
    )
    db.commit()

    row = _reload(run.id)
    assert row.git_sha == "abc123"
    assert row.git_dirty is True
    with new_session() as other:
        project = other.get(Project, run.project_id)
        assert project is not None
        assert project.workflow_sha == "sha1"


@pytest.mark.parametrize(
    ("before", "report", "after", "started"),
    [
        pytest.param(
            RunStatus.QUEUED,
            {"state": "queued"},
            RunStatus.QUEUED,
            False,
            id="queued-report-writes-nothing",
        ),
        pytest.param(
            RunStatus.RUNNING,
            {"state": "queued"},
            RunStatus.RUNNING,
            None,
            id="running-never-regresses-to-queued",
        ),
        pytest.param(
            RunStatus.CRASHED,
            {"state": "running"},
            RunStatus.CRASHED,
            None,
            id="terminal-never-resurrects",
        ),
        pytest.param(
            RunStatus.RUNNING,
            {"state": "exited", "exit_code": 0},
            RunStatus.RUNNING,
            None,
            id="exited-never-writes-a-terminal",
        ),
        pytest.param(
            RunStatus.QUEUED,
            {"state": "exited", "exit_code": 0},
            RunStatus.RUNNING,
            True,
            id="exited-on-queued-moves-to-running",
        ),
    ],
)
def test_a_backend_report_moves_the_status_only_forward_and_never_to_a_terminal(
    db: Session,
    before: RunStatus,
    report: dict,
    after: RunStatus,
    *,
    started: bool | None,
) -> None:
    """The flow's finalize is the only terminal writer, after the pull."""
    run = _run(db, before)

    apply_backend_status(db, run, JobStatusResponse(job_id="x", **report))
    db.commit()

    row = _reload(run.id)
    assert row.status is after
    assert row.completed_at is None
    if started is not None:
        assert (row.started_at is not None) is started


# --- transition closes the run's job ------------------------------------------


def _queue_job(db: Session, run: Run) -> None:
    queue.enqueue(db, "run", run.id, group_key=f"project:{run.project_id}")
    db.commit()


@pytest.mark.parametrize(
    "to",
    sorted(TERMINAL_STATUSES, key=lambda status: status.value),
    ids=lambda status: status.value,
)
def test_terminal_transition_closes_the_open_job_and_enqueues_one_archive_log(
    db: Session, to: RunStatus
) -> None:
    run = _run(db, RunStatus.RUNNING)
    _queue_job(db, run)

    won = transition(db, run.id, to)
    db.commit()

    assert won is True
    assert queue.open_job(db, "run", run.id) is None
    assert_one_archive_log(run.id)


def _open_stops(db: Session, run: Run) -> int:
    jobs = select(Job).where(
        Job.kind == "stop", Job.ref_id == run.id, Job.done_at.is_(None)
    )
    return len(db.scalars(jobs).all())


def test_a_budget_cancel_enqueues_an_archive_log_and_one_stop(db: Session) -> None:
    run = _run(db, RunStatus.RUNNING)
    user = add_user(db)
    run.user_id = user.id
    db.commit()

    assert cancel_for_budget(db, user.id) is True

    assert_one_archive_log(run.id)
    assert _open_stops(db, run) == 1

    assert cancel_for_budget(db, user.id) is False
    assert _open_stops(db, run) == 1


def test_a_budget_cancel_only_flags_a_run_a_worker_holds(db: Session) -> None:
    run = _run(db, RunStatus.RUNNING)
    run.user_id = add_user(db).id
    _queue_job(db, run)
    lease = queue.open_job(db, "run", run.id)
    lease.claimed_by = uuid.uuid4()
    lease.lease_until = db_now(timedelta(seconds=60))
    db.commit()

    assert cancel_for_budget(db, run.user_id) is False

    db.expire_all()
    held = queue.open_job(db, "run", run.id)
    assert (held.cancel_requested, held.cancel_reason) == (True, REASON_BUDGET)
    assert db.get(Run, run.id).status is RunStatus.RUNNING
    assert _open_stops(db, run) == 0


def test_a_second_terminal_write_keeps_one_archive_log(db: Session) -> None:
    run = _run(db, RunStatus.RUNNING)
    transition(db, run.id, RunStatus.FAILED)
    db.commit()
    assert transition(db, run.id, RunStatus.CANCELLED) is False
    db.commit()

    assert_one_archive_log(run.id)


def test_running_transition_leaves_the_job_open(db: Session) -> None:
    run = _run(db, RunStatus.QUEUED)
    _queue_job(db, run)

    transition(db, run.id, RunStatus.RUNNING)
    db.commit()

    assert queue.open_job(db, "run", run.id) is not None


def test_losing_terminal_transition_leaves_the_job_alone_and_enqueues_nothing(
    db: Session,
) -> None:
    run = _run(db, RunStatus.CANCELLED)
    _queue_job(db, run)

    lost = transition(db, run.id, RunStatus.FAILED)
    db.commit()

    assert lost is False
    assert queue.open_job(db, "run", run.id) is not None
    assert_no_archive_log(run.id)


def _settle_jobs(db: Session, run_id: uuid.UUID) -> list[Job]:
    return list(
        db.scalars(
            select(Job).where(
                Job.kind == "settle", Job.ref_id == run_id, Job.done_at.is_(None)
            )
        )
    )


@pytest.mark.parametrize(
    "to",
    sorted(TERMINAL_STATUSES, key=lambda status: status.value),
    ids=lambda status: status.value,
)
def test_terminal_transition_of_a_study_run_enqueues_one_settle_job(
    db: Session, to: RunStatus
) -> None:
    run = _study_linked_run(db, RunStatus.RUNNING)

    won = transition(db, run.id, to)
    db.commit()

    assert won is True
    (job,) = _settle_jobs(db, run.id)
    assert job.group_key == f"run:{run.id}"


def test_terminal_transition_of_a_plain_run_enqueues_no_settle_job(
    db: Session,
) -> None:
    run = _run(db, RunStatus.RUNNING)

    transition(db, run.id, RunStatus.COMPLETED)
    db.commit()

    assert _settle_jobs(db, run.id) == []


def test_losing_transition_of_a_study_run_enqueues_no_settle_job(
    db: Session,
) -> None:
    run = _study_linked_run(db, RunStatus.CANCELLED)

    lost = transition(db, run.id, RunStatus.FAILED)
    db.commit()

    assert lost is False
    assert _settle_jobs(db, run.id) == []
