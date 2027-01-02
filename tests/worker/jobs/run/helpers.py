"""Shared builders and fake backends for the run job tests."""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from datetime import timedelta
from typing import TYPE_CHECKING, NamedTuple

import pytest
from sqlalchemy import event

from pypsa_app.backend.database import db_now, get_engine, new_session
from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import (
    ComputeBackendRow,
    Project,
    Run,
    RunStatus,
    UserRole,
    utcnow,
)
from pypsa_app.backend.services.runs import control
from pypsa_app.backend.services.runs.budget import cancel_for_budget
from pypsa_app.backend.workdir.paths import project_dir, write_project_identity
from pypsa_app.worker.jobs.run import execute_run
from tests.support.fakes.compute import (
    FakeComputeBackend,
)
from tests.support.git import mark_checkout
from tests.support.hubstore import hub_bucket
from tests.support.timing import fast_timing
from tests.support.users import add_user, editor_access

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    from sqlalchemy.orm import Session

    from pypsa_app.worker.timing import Timing
    from runner import JobCreate, Stream
    from runner._models import JobStatusResponse, TailResponse

WORKFLOW_URL = "https://example.invalid/workflow.git"


@pytest.fixture
def bucket_mode(monkeypatch: pytest.MonkeyPatch) -> Generator[None]:
    """Server mode with a store bucket, where the hub publishes snapshots."""
    for _client in hub_bucket(monkeypatch):
        yield


class RunWorld(NamedTuple):
    project: Project
    backend: ComputeBackendRow


def _project(db: Session, **kwargs: object) -> Project:
    project = Project(name=f"p-{uuid.uuid4().hex[:8]}", **kwargs)
    db.add(project)
    db.commit()
    return project


def _make_checkout_dir(project: Project) -> None:
    """A `.git` marker, all `prepare` checks for, and the identity a delivery does."""
    mark_checkout(project_dir(project))
    write_project_identity(project)


def _backend(db: Session) -> ComputeBackendRow:
    backend = ComputeBackendRow(
        name=f"b-{uuid.uuid4().hex[:6]}",
        type="slurm-ssh",
        is_active=True,
    )
    db.add(backend)
    db.commit()
    return backend


def _queued_run(
    db: Session, project: Project, backend: ComputeBackendRow, **kwargs: object
) -> Run:
    """A QUEUED run with its job, submitted by an admin unless ``user_id`` says."""
    if "user_id" not in kwargs:
        kwargs["user_id"] = add_user(db, role=UserRole.ADMIN).id
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        backend_id=backend.id,
        workflow=kwargs.pop("workflow", WORKFLOW_URL),
        status=RunStatus.QUEUED,
        **kwargs,
    )
    db.add(run)
    queue.enqueue(db, "run", run.id, group_key=f"project:{project.id}")
    db.commit()
    return run


async def _execute(run: Run, timing: Timing | None = None):
    return await execute_run(run.id, adoption=False, timing=timing or fast_timing())


class _RouteCancelsAfterFirstTick(FakeComputeBackend):
    """Simulates the cancel route settling the row between two monitor ticks."""

    def __init__(
        self,
        statuses: list[JobStatusResponse | Exception],
        run_id: uuid.UUID,
        *,
        shares_storage: bool = True,
    ) -> None:
        super().__init__(statuses, shares_storage=shares_storage)
        self._run_id = run_id
        self._cancelled_row = False

    async def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        result = await super().status(job_id, workdir)
        if not self._cancelled_row:
            with new_session() as db:
                run = db.get(Run, self._run_id)
                run.status = RunStatus.CANCELLED
                run.status_reason = "cancelled by route"
                run.completed_at = utcnow()
                db.commit()
            self._cancelled_row = True
        return result


class _CancelsThenReports(FakeComputeBackend):
    """Settles the row through the cancel service on the first `status` call."""

    def __init__(
        self,
        statuses: list[JobStatusResponse | Exception],
        run_id: uuid.UUID,
    ) -> None:
        super().__init__(statuses)
        self._run_id = run_id
        self._done = False

    async def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        if not self._done:
            self._done = True
            with new_session() as other:
                run = other.get(Run, self._run_id)
                control.cancel_run(other, editor_access(run.project), run)
        return await super().status(job_id, workdir)


def _row_at_delivery(run_id: uuid.UUID, seen: list[dict[str, object]]) -> None:
    """Snapshot the row (status, completed_at, job) as `deliver_results` sees it."""
    with new_session() as peek:
        row = peek.get(Run, run_id)
        seen.append(
            {
                "status": row.status,
                "completed_at": row.completed_at,
                "job_open": queue.open_job(peek, "run", run_id) is not None,
            }
        )


def _running_run(
    db: Session, project: Project, backend: ComputeBackendRow, **kwargs: object
) -> Run:
    """A RUNNING row with its job open, as a dead worker leaves one."""
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        backend_id=backend.id,
        workflow=kwargs.pop("workflow", WORKFLOW_URL),
        status=RunStatus.RUNNING,
        **kwargs,
    )
    db.add(run)
    queue.enqueue(db, "run", run.id, group_key=f"project:{project.id}")
    db.commit()
    return run


async def _adopt(run: Run, timing: Timing | None = None):
    return await execute_run(run.id, adoption=True, timing=timing or fast_timing())


def _claim(db: Session, run: Run) -> None:
    """Lease the run's job to a worker, so a cancel only flags it."""
    job = queue.open_job(db, "run", run.id)
    job.claimed_by = uuid.uuid4()
    job.lease_until = db_now(timedelta(seconds=60))
    db.commit()


def _user_cancel(run_id: uuid.UUID) -> Callable[[Session], object]:
    """The cancel a user asks for, through the cancel service."""

    def cancel(session: Session) -> object:
        run = session.get(Run, run_id)
        return control.cancel_run(session, editor_access(run.project), run)

    return cancel


def _settle_cancelled(run_id: uuid.UUID, reason: str) -> Callable[[Session], object]:
    """Another writer settling the row, its job left open."""

    def settle(session: Session) -> None:
        run = session.get(Run, run_id)
        run.status = RunStatus.CANCELLED
        run.status_reason = reason
        run.completed_at = utcnow()
        session.commit()

    return settle


def _budget_cancel(run_id: uuid.UUID) -> Callable[[Session], object]:
    """The cancel the budget check asks for, on a run that has a user."""

    def cancel(session: Session) -> object:
        return cancel_for_budget(session, session.get(Run, run_id).user_id)

    return cancel


@contextmanager
def _one_failed_status_read() -> Generator[Callable[[], None]]:
    """Yield a function that makes the next read of a run's status alone fail."""
    armed = False

    def fail_once(*args: object) -> None:
        nonlocal armed
        if armed and str(args[2]).split()[:3] == ["SELECT", "runs.status", "FROM"]:
            armed = False
            msg = "db blip"
            raise RuntimeError(msg)

    def arm() -> None:
        nonlocal armed
        armed = True

    engine = get_engine()
    event.listen(engine, "before_cursor_execute", fail_once)
    try:
        yield arm
    finally:
        event.remove(engine, "before_cursor_execute", fail_once)


class _OutageBackend(FakeComputeBackend):
    """Calls `on_outage` in a second session once the backend is first unavailable.

    `cancel` fails too while `cancel_down` is set, and `ensure_env` while `env_down` is.
    """

    def __init__(
        self,
        statuses: list[JobStatusResponse | Exception],
        on_outage: Callable[[Session], object] | None = None,
        *,
        console: list[str | Exception] = (),
        shares_storage: bool = True,
    ) -> None:
        super().__init__(statuses, console=console, shares_storage=shares_storage)
        self.on_outage = on_outage
        self.cancel_down = True
        self.env_down = False
        self.polls = 0

    def _outage(self) -> None:
        on_outage, self.on_outage = self.on_outage, None
        if on_outage is not None:
            with new_session() as other:
                on_outage(other)

    async def ensure_env(self, workdir: str) -> None:
        if self.env_down:
            self._outage()
            msg = "env check unavailable"
            raise UnavailableError(msg)

    async def create(
        self, job_id: str, spec: JobCreate
    ) -> tuple[JobStatusResponse, bool]:
        try:
            return await super().create(job_id, spec)
        except UnavailableError:
            self._outage()
            raise

    async def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        self.polls += 1
        try:
            return await super().status(job_id, workdir)
        except UnavailableError:
            self._outage()
            raise

    async def tail(
        self,
        job_id: str,
        workdir: str,
        stream: Stream,
        offset: int,
        limit: int = 65536,
    ) -> TailResponse:
        try:
            return await super().tail(job_id, workdir, stream, offset, limit)
        except UnavailableError:
            self._outage()
            raise

    async def cancel(self, job_id: str, workdir: str) -> JobStatusResponse:
        result = await super().cancel(job_id, workdir)
        if self.cancel_down:
            msg = "cancel unavailable"
            raise UnavailableError(msg)
        return result
