"""The run job's phase order: supervise, execute, restore the workdir, and the entry."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
import signal
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.database import new_session
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.jobs.queue import RUN_ATTEMPTS_CAP
from pypsa_app.backend.models import (
    Project,
    Run,
    RunStatus,
    RunTransfer,
    StorePublishRequest,
)
from pypsa_app.backend.services.projects.history import commit_pending
from pypsa_app.backend.services.projects.publish import ensure_current, publish_project
from pypsa_app.backend.services.runs import console
from pypsa_app.backend.services.runs.compute import ExecHostMissingError
from pypsa_app.backend.services.runs.control import settle_and_stop
from pypsa_app.backend.services.runs.record import apply_events
from pypsa_app.backend.services.runs.status import (
    REASON_WORKDIR_UNAVAILABLE,
    REASON_WORKER_LOST,
    TERMINAL_STATUSES,
    transition,
)
from pypsa_app.backend.services.runs.transfer import site_transfer
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.paths import is_half_rebuilt
from pypsa_app.worker.jobs._metering import _MeterState
from pypsa_app.worker.jobs._runspec import RunNotFoundError, RunSpec, _resolve_backend
from pypsa_app.worker.jobs._stopping import (
    _convert_stop,
    _gate,
    _read_stop_request,
    _StopRequest,
    request_stop,
    stop_deferred,
)
from pypsa_app.worker.jobs.attempts import open_attempts
from pypsa_app.worker.jobs.run._finalize import _epilogue
from pypsa_app.worker.jobs.run._launch import (
    _load_spec,
    _mint_store_token,
    _stop_requested,
    launch,
    prepare,
)
from pypsa_app.worker.jobs.run._monitor import monitor
from pypsa_app.worker.jobs.run._outcome import (
    CommitFailedError,
    WorkflowFailedError,
    _Ending,
    _Outcome,
    _outcome_for,
    _Phase,
)
from pypsa_app.worker.jobs.run._transfers import _put_run_folder_back
from pypsa_app.worker.scope import job_scope
from pypsa_app.worker.timing import REAL, Timing
from runner import Progress

if TYPE_CHECKING:
    import uuid

    from pypsa_app.backend.services.runs.compute import ComputeBackend

logger = logging.getLogger(__name__)


def _choose_transfer(*, shares_storage: bool) -> RunTransfer:
    """How the run's files reach a backend and its results come back."""
    if shares_storage:
        return RunTransfer.IN_PLACE
    return RunTransfer(site_transfer().kind)


async def _supervise(
    spec: RunSpec, backend: ComputeBackend, *, adoption: bool, timing: Timing
) -> RunStatus | None:
    """Run the body once the spec is loaded and the backend resolved.

    It is a fresh launch or a monitor resumed over a job a dead worker created.

    The ending is computed once as an `_Outcome` and `_epilogue` carries it out once,
    `WorkerStopping` on a live row skipping it. Returns the row's settled status, None
    when nothing was written, and raises `WorkflowFailedError` when the row settles
    FAILED or CRASHED.
    """
    phase = _Phase.MONITOR if adoption else _Phase.PREPARE
    exc: BaseException | None = None
    meter = _MeterState()
    # An adopted job was launched with the kind on its row.
    transfer = spec.transfer if adoption else None
    spec = dataclasses.replace(
        spec,
        transfer=transfer or _choose_transfer(shares_storage=backend.shares_storage),
    )
    try:
        if adoption:
            result = await monitor(
                spec,
                backend,
                console_offset=console.resume(spec.run_id),
                events_offset=0,
                timing=timing,
                meter=meter,
            )
        else:
            prepare(spec)
            if (stop := _stop_requested(spec.run_id)) is not None:
                raise stop  # noqa: TRY301 caught just below, mapped by `_outcome_for`
            phase = _Phase.LAUNCH
            spec = dataclasses.replace(
                spec, store_token=await _mint_store_token(spec, backend)
            )
            await launch(spec, backend, timing)
            phase = _Phase.MONITOR
            result = await monitor(spec, backend, timing=timing, meter=meter)
        outcome = _Outcome.for_job(result)
    except BaseException as caught:  # noqa: BLE001 the ending is computed and re-raised below, after the epilogue
        exc = _convert_stop(caught)
        outcome = _outcome_for(exc, phase=phase, adoption=adoption)
        # Only a live row has an adopter to hand the job to.
        if (
            outcome.ending is _Ending.SKIP_RELEASED
            and phase is not _Phase.PREPARE
            and _read_stop_request(spec.run_id) is _StopRequest.SETTLED
        ):
            outcome = dataclasses.replace(outcome, ending=_Ending.STOP_ONLY)
    settled = await _epilogue(spec, backend, outcome, timing)

    if exc is not None:
        if outcome.reraise:
            raise exc
        logger.warning(
            "run %s ending swallowed after settling",
            spec.run_id,
            exc_info=exc,
        )
    if settled is RunStatus.COMPLETED and exc is None:
        logger.info(
            "Run adoption completed" if adoption else "Run completed",
            extra={"workflow": spec.workflow_url, "configfile": spec.configfile},
        )
    if settled in (RunStatus.FAILED, RunStatus.CRASHED):
        msg = f"run {spec.run_id} ended {settled.value}"
        raise WorkflowFailedError(msg)
    return settled


async def execute_run(
    run_id: uuid.UUID, *, adoption: bool, timing: Timing = REAL
) -> RunStatus | None:
    """Execute the run ``run_id`` to a settled status, the worker child's body.

    ``adoption`` resumes monitoring a job a dead worker created and never calls
    ``prepare``, which truncates the console log being resumed. Returns the settled
    status (None when the row vanished), raises `WorkflowFailedError` on FAILED or
    CRASHED and re-raises `WorkerStopping`.
    """
    with job_scope(run_id=run_id):
        spec = _load_spec(run_id)
        logger.info(
            "Run adoption started" if adoption else "Run started",
            extra={"workflow": spec.workflow_url, "configfile": spec.configfile},
        )
        backend = _resolve_backend(spec.backend_id, spec.project_id)
        _gate.settled = False
        _gate.stopping = False
        try:
            return await _supervise(spec, backend, adoption=adoption, timing=timing)
        except asyncio.CancelledError as cancelled:
            # A stop landing in the epilogue, outside `_supervise`'s own try.
            converted = _convert_stop(cancelled)
            if converted is cancelled:
                raise
            raise converted from cancelled
        finally:
            try:
                await backend.stop()
            except asyncio.CancelledError as cancelled:
                # A SIGTERM landing while the backend stops.
                converted = _convert_stop(cancelled)
                if converted is cancelled:
                    raise
                raise converted from cancelled


async def _execute(run_id: uuid.UUID, *, adoption: bool) -> None:
    task = asyncio.current_task()
    assert task is not None  # noqa: S101 running inside asyncio.run
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, request_stop, task)
    await execute_run(run_id, adoption=adoption)


_PROGRESS_INTERVAL = 1.0


def _unpublished(project_id: uuid.UUID) -> bool:
    """Whether the project's workdir holds something no snapshot does."""
    with new_session() as db:
        project = db.get(Project, project_id)
        return project is not None and (
            project.snapshot_version is None
            or db.scalar(
                select(StorePublishRequest.id)
                .where(StorePublishRequest.project_id == project_id)
                .limit(1)
            )
            is not None
        )


def _restore_workdir(run_id: uuid.UUID, *, eager: bool) -> bool:
    """Commit what changed while queued, then rebuild a cold or stale workdir.

    Without a bucket there are no snapshots, so nothing is published or rebuilt.

    The rebuild reports its progress as run events. False when the commit failed or
    the store could not be read.
    """
    with new_session() as db:
        run = db.get(Run, run_id)
        if run is None:
            return True
        project_id, user_id = run.project_id, run.user_id
        unfinished = settings.store_bucket_enabled and is_half_rebuilt(run.project)
    last = 0.0
    reported = False

    def progress(done: int, total: int) -> None:
        nonlocal last, reported
        now = time.monotonic()
        if now - last < _PROGRESS_INTERVAL:
            return
        last = now
        reported = True
        with new_session() as db:
            row = db.get(Run, run_id)
            if row is not None:
                event = Progress(ts=datetime.now(UTC), done=done, total=total)
                apply_events(db, row, [event])
                db.commit()

    try:
        if unfinished:
            # Else the commit takes the files not placed yet as deleted.
            ensure_current(project_id, progress=progress, own_run=run_id, eager=eager)
        _put_run_folder_back(run_id)
        # Ahead of the publish, so the run is of a commit and its snapshot holds it.
        try:
            commit_pending(project_id, user_id=user_id)
        except Exception as exc:
            raise CommitFailedError(exc) from exc
        # The bucket must hold an input before the run overwrites it, and a cluster
        # materialises what this publishes.
        if settings.store_bucket_enabled:
            if _unpublished(project_id):
                publish_project(project_id)
            ensure_current(project_id, progress=progress, own_run=run_id, eager=eager)
    except Exception as exc:
        logger.exception("Restoring the workdir failed", extra={"run_id": str(run_id)})
        committing = isinstance(exc, CommitFailedError)
        reason = exc.reason if committing else REASON_WORKDIR_UNAVAILABLE
        with stop_deferred(), new_session() as db:
            transition(db, run_id, RunStatus.FAILED, reason=reason)
            queue.mark_done(db, "run", run_id)
            db.commit()
        return False
    if reported:
        with new_session() as db:
            row = db.get(Run, run_id)
            if row is not None:
                row.jobs_finished = None
                row.total_job_count = None
                db.commit()
    return True


def _shares_storage(run_id: uuid.UUID) -> bool:
    """Return whether the run's backend works in the hub's own workdir.

    True when the run or its backend row is gone, which `execute_run` reports.
    Raises `UnavailableError` when the backend cannot be built.
    """
    try:
        with new_session() as db:
            run = db.get(Run, run_id)
            if run is None or run.backend_id is None:
                return True
            backend_id, project_id = run.backend_id, run.project_id
        return _resolve_backend(backend_id, project_id).shares_storage
    except RunNotFoundError:
        return True


def _fail_without_exec_host(run_id: uuid.UUID, exc: ExecHostMissingError) -> None:
    """Settle a run without an exec host, which a retry would not change.

    Only this error's detail becomes the reason, another unavailable detail may
    carry paths.
    """
    logger.warning("Run failed: %s", exc.detail)
    with stop_deferred(), new_session() as db:
        transition(db, run_id, RunStatus.FAILED, reason=exc.detail)
        queue.mark_done(db, "run", run_id)
        db.commit()


def entry(run_id: uuid.UUID) -> int:
    """Run the `run` child: close a settled run, give up past the cap, else run it."""
    with new_session() as db:
        run = db.get(Run, run_id)
        status = None if run is None else run.status
        if status is None or status in TERMINAL_STATUSES:
            queue.mark_done(db, "run", run_id)
            db.commit()
            return 0
    attempts = open_attempts("run", run_id)
    if attempts > RUN_ATTEMPTS_CAP:
        logger.warning("Run gave up after %d attempts", attempts)
        with stop_deferred(), new_session() as db:
            settle_and_stop(db, run_id, RunStatus.CRASHED, reason=REASON_WORKER_LOST)
            queue.mark_done(db, "run", run_id)
            db.commit()
        return 0
    # An adopted run is already writing the workdir, which a rebuild would wipe.
    if status is not RunStatus.RUNNING:
        try:
            shares_storage = _shares_storage(run_id)
        except ExecHostMissingError as exc:
            _fail_without_exec_host(run_id, exc)
            return 0
        if not _restore_workdir(run_id, eager=shares_storage):
            return 0
    # A FAILED or CRASHED row is settled, which is this job's outcome.
    with contextlib.suppress(WorkflowFailedError):
        asyncio.run(_execute(run_id, adoption=status is RunStatus.RUNNING))
    return 0
