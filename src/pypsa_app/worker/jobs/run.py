"""The body of a claimed ``run`` job, local or HPC alike.

``execute_run`` loads the run row, resolves its ``ComputeBackend`` and drives the run
through ``prepare``, ``launch``, ``monitor`` and ``finalize``
(``services/runs/compute/``). ``launch`` and ``monitor`` only observe, the ending is
computed once as an ``_Outcome`` and ``finalize`` settles the outputs before it
writes the terminal status through the guarded ``transition``, so the run reads RUNNING
while they settle. The reconcile sweep, the cancel service and ``delete_run`` are the
only other terminal writers.

A cancel request is the ``cancel_requested`` flag on the run's open job row, read on
every monitor tick and during the busy poll, and a row settled by anyone else also stops
the job. ``WorkerStopping`` leaves the job live and the row untouched for the adopting
worker, which resumes at ``monitor`` from the app-side console offset. A stop the
backend never confirms is handed to a ``stop`` job, which keeps cancelling and metering
the job after the row settles, and a final usage sample a confirmed stop fails to take
is handed to a ``meter`` job, which retries it.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import itertools
import logging
import signal
import time
import uuid  # noqa: TC003 RunSpec is a dataclass, its hints resolve at runtime
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import Enum, auto
from typing import TYPE_CHECKING, Literal

from sqlalchemy import func, select, update

from pypsa_app.backend import jobs
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import DomainError, NotFoundError, UnavailableError
from pypsa_app.backend.jobs import RUN_ATTEMPTS_CAP
from pypsa_app.backend.models import (
    ComputeBackendRow,
    ConfigRevision,
    Meter,
    Project,
    Run,
    RunStatus,
    StorePublishRequest,
    StudyRun,
)
from pypsa_app.backend.services.configs.fold import render_yaml
from pypsa_app.backend.services.configs.resolve import revision_overlay
from pypsa_app.backend.services.metering.compute import record_run_samples, run_meter
from pypsa_app.backend.services.networks.reconcile import reconcile, settle_run_version
from pypsa_app.backend.services.projects.publish import (
    ensure_current,
    publish_project,
    request_publish,
    store_run_log,
)
from pypsa_app.backend.services.runs import storage
from pypsa_app.backend.services.runs.budget import SoftWarning, enforce_wallet
from pypsa_app.backend.services.runs.callback import send_pending
from pypsa_app.backend.services.runs.compute import BackendBusyError
from pypsa_app.backend.services.runs.compute.resolve import resolve_backend
from pypsa_app.backend.services.runs.control import stop_job
from pypsa_app.backend.services.runs.job_logs import enrich_failed_jobs
from pypsa_app.backend.services.runs.record import apply_events
from pypsa_app.backend.services.runs.status import (
    REASON_ADOPTION_FAILED,
    REASON_BACKEND_UNREACHABLE,
    REASON_JOB_UNKNOWN,
    REASON_NONZERO_EXIT,
    REASON_PREPARATION_FAILED,
    REASON_PROCESS_DIED,
    REASON_SUBMIT_FAILED,
    REASON_WORKDIR_UNAVAILABLE,
    REASON_WORKER_LOST,
    TERMINAL_STATUSES,
    apply_backend_status,
    transition,
)
from pypsa_app.backend.services.runs.tokens import mint_run_token
from pypsa_app.backend.services.store.verify_evidence import Evidence, workdir_evidence
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.paths import (
    exclude_app_dir,
    is_checkout,
    project_dir,
    run_config_file,
    run_configfile,
)
from pypsa_app.backend.workdir.record import RECORD_SUFFIX
from pypsa_app.backend.workflows.profile import retrieved_rows
from pypsa_app.worker.jobs.attempts import open_attempts
from pypsa_app.worker.scope import job_scope
from pypsa_app.worker.timing import REAL, Timing
from runner.events import SCHEMA_VERSION, Progress, parse_events
from runner.models import JobCreate, SiteStore, UsageSample

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.runs.compute import ComputeBackend, ProposalState
    from runner.control import Stream
    from runner.models import JobStatusResponse

logger = logging.getLogger(__name__)

# `UnavailableError` retries `launch` makes after the first attempt.
LAUNCH_ATTEMPTS = 3

# Bytes requested per tail call, a chunk this long may be only part of the backlog.
TAIL_LIMIT = 65536
# Chunks one drain of a running job reads at most, 1 MiB; the next tick goes on.
_LIVE_DRAIN_CHUNKS = 16


class RunNotFoundError(RuntimeError):
    """There is no runnable row (or backend, or project) behind this job."""


class WorkflowFailedError(RuntimeError):
    """The run ended FAILED or CRASHED, so the job body fails with it."""


class WorkerStopping(BaseException):
    """Raised by the child's SIGTERM handler, leaving the run and its job live for the
    adopting worker, never inside ``stop_deferred``.
    """


class _StopGate:
    """Whether a stop may raise now."""

    deferred = False
    stopping = False
    settled = False


_gate = _StopGate()


@contextmanager
def stop_deferred() -> Iterator[None]:
    """Hold off ``WorkerStopping`` across a write that must reach its callback, a stop
    arriving inside is dropped.
    """
    _gate.deferred = True
    try:
        yield
    finally:
        _gate.deferred = False


def deliver_stop() -> None:
    """Raise ``WorkerStopping`` on SIGTERM unless deferred."""
    if _gate.deferred:
        return
    raise WorkerStopping


def request_stop(task: asyncio.Task[object]) -> None:
    """Cancel ``task`` on SIGTERM unless deferred, settled or done.

    A signal that landed inside the deferred region is dispatched after ``deferred``
    cleared, ``settled`` covers it.
    """
    if _gate.deferred or _gate.settled or task.done():
        return
    _gate.stopping = True
    task.cancel()


class PreparationError(RuntimeError):
    """The workflow clone could not be brought into a runnable state."""


class _BackendUnreachableError(RuntimeError):
    """Too many consecutive transient errors polling the compute backend."""


class _SettledElsewhereError(RuntimeError):
    """Another writer settled the row before or during launch."""


class _CancelledBeforeCreateError(RuntimeError):
    """The job carries the cancel flag and the backend never created anything."""


@dataclass(frozen=True)
class RunSpec:
    """Everything the run needs off the run row, read once so no session stays open for
    the length of the run.
    """

    run_id: uuid.UUID
    project_id: uuid.UUID
    backend_id: uuid.UUID
    backend_name: str
    # The checkout the run executes in, and whether it is the user's own
    # (registered) directory rather than an app-provisioned clone.
    workdir: Path
    in_place: bool
    workflow_url: str
    configfile: str | None
    snakemake_args: list[str] | None
    # Workflow-declared cache patterns the backend's push must not delete.
    keep: list[str]
    # The immutable revision whose folded YAML is the run's configfile.
    config_revision_id: uuid.UUID | None = None
    # The run's plaintext bearer token, None for a run without store writes.
    store_token: str | None = None
    # The site step proposes the snapshot, which the hub commits.
    store_mode: bool = False
    # The project's retrieved roots, handed to an ssh-courier run.
    retrieved: list[str] = dataclasses.field(default_factory=list)


def _store_mode(*, shares_storage: bool) -> bool:
    """Whether the run's outputs reach the hub as a proposal from its site."""
    return not shares_storage


def _convert_stop(exc: BaseException) -> BaseException:
    """Turn a `request_stop` cancellation into `WorkerStopping`, pass others through."""
    if not (isinstance(exc, asyncio.CancelledError) and _gate.stopping):
        return exc
    asyncio.current_task().uncancel()  # type: ignore[union-attr]
    _gate.stopping = False
    stopping = WorkerStopping()
    stopping.__cause__ = exc
    return stopping


def _spec_from(run: Run) -> RunSpec:
    """Flatten a run and its project into the values the run works from."""
    project = run.project
    backend = run.backend
    if (
        run.backend_id is None
        or run.project_id is None
        or project is None
        or backend is None
    ):
        msg = f"run {run.id} has no backend or project to execute in"
        raise RunNotFoundError(msg)
    in_place = project.path is not None
    return RunSpec(
        run_id=run.id,
        project_id=project.id,
        backend_id=run.backend_id,
        backend_name=backend.name,
        workdir=project_dir(project),
        in_place=in_place,
        workflow_url=run.workflow,
        configfile=run_configfile(run.id),
        snakemake_args=run.snakemake_args,
        keep=run.keep or [],
        config_revision_id=run.config_revision_id,
        retrieved=list(retrieved_rows(project)),
    )


def _load_spec(run_id: uuid.UUID) -> RunSpec:
    """Read the run row once, closing the job when the row is gone."""
    with new_session() as db:
        run = db.get(Run, run_id)
        if run is not None:
            return _spec_from(run)
        jobs.mark_done(db, "run", run_id)
        db.commit()
    msg = f"no run row for job {run_id}"
    raise RunNotFoundError(msg)


def _resolve_backend(backend_id: uuid.UUID) -> ComputeBackend:
    """The compute backend for a run's backend row, built from it directly."""
    with new_session() as db:
        backend = db.get(ComputeBackendRow, backend_id)
    if backend is None:
        msg = f"backend {backend_id} no longer exists"
        raise RunNotFoundError(msg)
    return resolve_backend(backend)


def _job_create(spec: RunSpec) -> JobCreate:
    return JobCreate(
        workdir_path=str(spec.workdir),
        configfile=spec.configfile,
        snakemake_args=spec.snakemake_args,
        max_duration_seconds=settings.run_max_duration,
        keep=spec.keep,
        store_host=settings.store_host,
        store_token=spec.store_token,
        site_store=(
            SiteStore(
                project_id=str(spec.project_id),
                exclude=settings.store_exclude,
                lazy=[f"*{RECORD_SUFFIX}"],
                courier="bucket" if settings.store_bucket_enabled else "ssh",
                retrieved=spec.retrieved,
            )
            if spec.store_mode
            else None
        ),
    )


async def _mint_store_token(spec: RunSpec, backend: ComputeBackend) -> str | None:
    """Mint and commit the run's store token for a fresh launch.

    A row that already holds a hash comes from an earlier attempt whose plaintext
    died with its worker. `create` is idempotent on the run id, so a job that attempt
    created is handed back and keeps the token it was launched with: the hash stays.
    With no such job the hash is replaced, so the new job is not launched tokenless.
    A probe that fails otherwise leaves the hash alone, never revoking a live job.
    """
    if not settings.run_tokens_enabled:
        return None
    with new_session() as db:
        minted = db.get_one(Run, spec.run_id).store_token_hash is not None
    if minted and not await _no_backend_job(spec, backend):
        return None
    with new_session() as db:
        token = mint_run_token(db, spec.run_id)
        db.commit()
    return token


async def _no_backend_job(spec: RunSpec, backend: ComputeBackend) -> bool:
    """Whether the backend positively reports no job for the run."""
    try:
        await backend.status(str(spec.run_id), str(spec.workdir))
    except NotFoundError:
        return True
    except DomainError:
        logger.warning(
            "Probing run %s for an earlier job failed, its token kept",
            spec.run_id,
            exc_info=True,
        )
    return False


def _adopt_store_token(run: Run, status: JobStatusResponse) -> None:
    """Point the row's hash at the token of the job `create` handed back.

    The probe in `_mint_store_token` cannot see a launch still staging, so a
    replaced hash would strand the token that launch finishes with.
    """
    digest = status.store_token_digest
    if digest is None or digest == run.store_token_hash:
        return
    logger.warning("Run %s adopted an earlier job, its store token restored", run.id)
    run.store_token_hash = digest


def prepare(spec: RunSpec) -> None:
    """Validate the workflow clone is there, and leave it ready to execute.

    A run that finds no clone fails preparation, the clone task is the only clone-maker.
    A registered project's directory runs as-is.
    """
    if not is_checkout(spec.workdir):
        if spec.in_place:
            msg = f"project directory is not a git repository: {spec.workdir}"
        else:
            msg = (
                f"project workdir {spec.workdir} has no workflow clone; clone one first"
            )
        raise PreparationError(msg)
    exclude_app_dir(spec.workdir)
    # A stale log from an earlier attempt must not be appended to, since monitor
    # tails console output from offset 0.
    storage.console_log_path(spec.run_id).unlink(missing_ok=True)


def write_run_config(spec: RunSpec) -> None:
    """Write the run's config layers, without the default, where its configfile
    points.

    Every attempt writes the same bytes, since the revision is immutable.
    """
    with new_session() as db:
        revision = (
            db.get(ConfigRevision, spec.config_revision_id)
            if spec.config_revision_id is not None
            else None
        )
        if revision is None:
            msg = f"run {spec.run_id} has no config revision"
            raise PreparationError(msg)
        text = render_yaml(revision_overlay(db, revision))
        project = db.get(Project, spec.project_id)
        if project is None:
            msg = f"project {spec.project_id} no longer exists"
            raise PreparationError(msg)
        run_config_file(project, spec.run_id).write_text(text)


async def launch(
    spec: RunSpec, backend: ComputeBackend, timing: Timing = REAL
) -> JobStatusResponse:
    """Create the job and apply its first status onto the row.

    The row reads RUNNING from the launch, the backend's `queued` is only its own
    pre-start window. Raises `_SettledElsewhereError` for a row already terminal when
    `create()` returns. The project env is installed before `launched_at` is taken,
    so install time is not billed.

    A job handed back from an earlier attempt keeps the token it was launched with,
    so the row takes that token's digest over one `_mint_store_token` replaced.

    A `BackendBusyError` keeps the run QUEUED and polling until it is admitted, settled
    or cancelled. An `UnavailableError` is retried `LAUNCH_ATTEMPTS` times before it
    propagates. The stamp is that of the first attempt that may have created the VM:
    a lost reply may hide a spawned VM, so an `UnavailableError` keeps it, while a
    `BackendBusyError` created nothing and resets it. The billed span therefore
    includes, for up to `LAUNCH_ATTEMPTS` failed creates, the full elapsed time of
    each failed request, its `launch_retry_seconds` sleep and the `ensure_env`
    re-check that follows it. That time has no fixed bound: the exec host's read
    timeout applies per read, not per request, and `ensure_env` has none.
    """
    retries = 0
    launched_at: datetime | None = None
    await asyncio.to_thread(write_run_config, spec)
    while True:
        try:
            # Ahead of `create` so an install of minutes stays out of the billed span.
            await backend.ensure_env(str(spec.workdir))
            if launched_at is None:
                launched_at = timing.now()
            status, created = await backend.create(str(spec.run_id), _job_create(spec))
        except BackendBusyError as exc:
            launched_at = None
            if (stop := _stop_requested(spec.run_id)) is not None:
                raise stop from exc
            await timing.sleep(timing.busy_poll_seconds)
        except UnavailableError:
            if retries >= LAUNCH_ATTEMPTS:
                raise
            retries += 1
            logger.warning(
                "Launch of run %s failed transiently, retry %d/%d",
                spec.run_id,
                retries,
                LAUNCH_ATTEMPTS,
                exc_info=True,
            )
            await timing.sleep(timing.launch_retry_seconds)
        else:
            break
    with new_session() as db:
        run = db.get(Run, spec.run_id)
        if run is None:
            msg = f"run {spec.run_id} vanished before launch could record it"
            raise RunNotFoundError(msg)
        if run.status in TERMINAL_STATUSES:
            raise _SettledElsewhereError
        if not created:
            _adopt_store_token(run, status)
        # The host's authenticated reply and the worker's clock are the billing span,
        # nothing the guest writes is.
        if status.vm_cpus is not None:
            run.vm_cpus = status.vm_cpus
            run.launched_at = run.launched_at or launched_at
        apply_backend_status(db, run, status)
        if run.status is RunStatus.QUEUED:
            transition(db, run.id, RunStatus.RUNNING)
        db.commit()
    return status


async def _drain(
    backend: ComputeBackend, spec: RunSpec, stream: Stream, offset: int
) -> tuple[str, int]:
    """Tail `stream` from `offset` until a chunk comes back short of the limit.

    Short is measured in bytes consumed (`next_offset - offset`), never
    `len(chunk.data)`, since multi-byte UTF-8 decoded with `errors="replace"` can fill
    the byte limit with fewer characters. A full chunk the backend cut back to a
    UTF-8 boundary consumes up to 3 bytes less and is not short. A running job's
    drain stops after `_LIVE_DRAIN_CHUNKS`, so steady output cannot hold the monitor
    away from cancellation and metering; an exited one drains to the end.
    """
    parts: list[str] = []
    for turn in itertools.count(1):
        chunk = await backend.tail(
            str(spec.run_id), str(spec.workdir), stream, offset, TAIL_LIMIT
        )
        if chunk.data:
            parts.append(chunk.data)
        consumed = chunk.next_offset - offset
        offset = chunk.next_offset
        if consumed <= TAIL_LIMIT - 4 or (
            not chunk.exited and turn >= _LIVE_DRAIN_CHUNKS
        ):
            break
    return "".join(parts), offset


async def _apply_event_text(
    db: Session, run: Run, backend: ComputeBackend, spec: RunSpec, text: str
) -> tuple[int, bool]:
    """Apply a drained events chunk, returning (parsed count, schema mismatch)."""
    events = parse_events(text)
    applied = apply_events(db, run, events)
    await enrich_failed_jobs(backend, str(spec.workdir), applied.failures)
    if applied.schema_mismatch is None:
        return len(events), False
    logger.warning(
        "run %s events carry schema version %d, this worker reads %d; telemetry stops",
        spec.run_id,
        applied.schema_mismatch,
        SCHEMA_VERSION,
    )
    return len(events), True


@dataclass(frozen=True)
class MonitorResult:
    """What `monitor` hands back: the job's final status and its event count."""

    status: JobStatusResponse
    events_seen: int  # parsed events across every tick of this monitor
    schema_mismatch: bool = False  # the header carried another schema version
    cancel_requested: bool = False  # the job row carried the cancel flag
    stop_confirmed: bool = False  # a cancel came back, so the job is terminal

    @property
    def needs_stop(self) -> bool:
        """Neither the exit nor a cancel confirmed the job down."""
        return self.status.state != "exited" and not self.stop_confirmed


async def monitor(
    spec: RunSpec,
    backend: ComputeBackend,
    console_offset: int = 0,
    events_offset: int = 0,
    *,
    timing: Timing,
    meter: _MeterState,
) -> MonitorResult:
    """Poll the job to completion, tailing console and events, never writing a terminal.

    Offsets are 0 for a fresh launch, and for an adopted run the app-side log's size
    (console) plus 0 (events), the event log replaying onto idempotent upserts.

    A terminal row or a job row's cancel flag asks a job that has not exited to stop
    once and gives it `timing.settled_exit_timeout` to exit.

    An `UnavailableError` is retried in place, even once the job has exited, so the
    final drain is not dropped. Past `timing.max_monitor_errors` in a row it
    raises `_BackendUnreachableError`. The console drain is persisted before the events
    drain, so a transient events error never re-fetches it. An events header with
    another schema version stops the events drain for the rest of the run.
    """
    consecutive_errors = 0
    events_seen = 0
    events_stopped = False
    cancel_requested = False
    stop_confirmed = False
    stop_deadline: float | None = None
    while True:
        try:
            status = await backend.status(str(spec.run_id), str(spec.workdir))
            if status.state == "exited":
                # Stamped before the drains, so a drain retry never moves it later.
                _commit_stop(spec, timing)
            console_text, console_offset = await _drain(
                backend, spec, "console", console_offset
            )
            if console_text:
                storage.append_console(spec.run_id, console_text)
            events_text = ""
            if not events_stopped:
                events_text, events_offset = await _drain(
                    backend, spec, "events", events_offset
                )
        except UnavailableError as exc:
            # Any other `DomainError` (`NotFoundError` included) propagates, only an
            # `UnavailableError` is retried in place.
            consecutive_errors += 1
            if consecutive_errors >= timing.max_monitor_errors:
                raise _BackendUnreachableError from exc
            if stop_deadline is not None and timing.monotonic() >= stop_deadline:
                return MonitorResult(
                    status,
                    events_seen,
                    events_stopped,
                    cancel_requested,
                    stop_confirmed,
                )
            await timing.sleep(timing.monitor_interval)
            continue

        consecutive_errors = 0
        with new_session() as db:
            run = db.get(Run, spec.run_id)
            if run is None:
                msg = f"run {spec.run_id} vanished mid-monitor"
                raise RunNotFoundError(msg)
            # Only `finalize` writes a terminal, so one here was settled elsewhere.
            settled_elsewhere = run.status in TERMINAL_STATUSES
            job = jobs.open_job(db, "run", spec.run_id)
            cancel_requested = cancel_requested or (
                job is not None and job.cancel_requested
            )
            if events_text:
                parsed, mismatch = await _apply_event_text(
                    db, run, backend, spec, events_text
                )
                events_seen += parsed
                events_stopped = events_stopped or mismatch
            apply_backend_status(db, run, status)
            await _meter_tick(
                db, run, backend, spec, timing, meter, exited=status.state == "exited"
            )
            db.commit()

        if (
            (settled_elsewhere or cancel_requested)
            and status.state != "exited"
            and stop_deadline is None
        ):
            stop_confirmed = await _cancel_and_stamp(spec, backend, timing)
            stop_deadline = timing.monotonic() + timing.settled_exit_timeout
        if status.state == "exited":
            return MonitorResult(
                status, events_seen, events_stopped, cancel_requested, stop_confirmed
            )
        if stop_deadline is not None and timing.monotonic() >= stop_deadline:
            return MonitorResult(
                status, events_seen, events_stopped, cancel_requested, stop_confirmed
            )
        await timing.sleep(timing.monitor_interval)


def _usage_interval(run: Run, timing: Timing) -> float:
    """Slurm's `sacct` is memoised for 120 s, so it is polled less often."""
    if run_meter(run.backend) is Meter.COMPUTE:
        return timing.slurm_usage_interval
    return timing.usage_interval


@dataclass
class _MeterState:
    """What one supervision remembers between meters."""

    last_usage: float | None = None
    soft_warning: SoftWarning = dataclasses.field(default_factory=SoftWarning)


def vm_usage(run: Run, now: datetime) -> list[UsageSample]:
    """The run VM's cumulative core-seconds over the row's span, empty without one.

    A run already active at the upgrade that added the span has none, since adoption
    never launches, so it stays unbilled until it ends. There is no fallback.
    """
    if run.vm_cpus is None or run.launched_at is None:
        return []
    end = min(run.stopped_at or now, now)
    seconds = max(0.0, (end - run.launched_at).total_seconds())
    return [
        UsageSample(
            job_id="vm",
            unit="core_second",
            quantity=run.vm_cpus * seconds,
            watermark=seconds,
        )
    ]


def _stamp_stop(db: Session, run: Run, timing: Timing) -> None:
    """Record when the worker first saw a microVM run exited, first write wins."""
    db.execute(
        update(Run)
        .where(Run.id == run.id, Run.vm_cpus.is_not(None))
        .values(stopped_at=func.coalesce(Run.stopped_at, timing.now()))
    )
    db.refresh(run, ["stopped_at"])


def _commit_stop(spec: RunSpec, timing: Timing) -> None:
    """Stamp and commit the stop of a run in its own session."""
    with new_session() as db:
        run = db.get(Run, spec.run_id)
        if run is None:
            msg = f"run {spec.run_id} vanished mid-monitor"
            raise RunNotFoundError(msg)
        _stamp_stop(db, run, timing)
        db.commit()


async def _cancel_and_stamp(
    spec: RunSpec, backend: ComputeBackend, timing: Timing
) -> bool:
    """Ask the job to stop, fixing the billing cutoff once the stop is confirmed."""
    confirmed = await _best_effort_cancel(spec, backend)
    if confirmed:
        _commit_stop(spec, timing)
    return confirmed


async def _meter_tick(
    db: Session,
    run: Run,
    backend: ComputeBackend,
    spec: RunSpec,
    timing: Timing,
    meter: _MeterState,
    *,
    exited: bool,
) -> None:
    """Stamp the stop of a run seen exited, then meter once per usage interval."""
    if exited:
        _stamp_stop(db, run, timing)
    now = timing.monotonic()
    if meter.last_usage is not None and (
        now - meter.last_usage < _usage_interval(run, timing)
    ):
        return
    meter.last_usage = now
    await _record_usage(db, run, backend, spec, timing=timing)
    db.commit()
    await _enforce_wallet(db, run, meter.soft_warning)


async def _enforce_wallet(db: Session, run: Run, warning: SoftWarning) -> None:
    """Settle the user's runs once a committed sample overdraws a hard wallet."""
    if settings.billing_enabled and run.user_id is not None:
        for settled in enforce_wallet(db, run.user_id, warning):
            await stop_job(settled.run_id)
            if settled.callback is not None:
                send_pending(settled.callback)


async def _record_usage(
    db: Session,
    run: Run,
    backend: ComputeBackend,
    spec: RunSpec,
    *,
    timing: Timing,
    final: bool = False,
) -> bool:
    """Meter the job's cumulative usage into `db`, False when the backend could not
    report it, the error logged.
    """
    if run_meter(run.backend) is Meter.COMPUTE:
        try:
            samples = await backend.usage(
                str(spec.run_id), str(spec.workdir), final=final
            )
        except Exception:
            logger.warning(
                "usage metering failed for run %s", spec.run_id, exc_info=True
            )
            return False
    else:
        samples = vm_usage(run, timing.now())
    record_run_samples(db, run, samples)
    return True


def _hand_over_meter(db: Session, run_id: uuid.UUID) -> None:
    """Open a `meter` job that retries the final sample until the backend reports it,
    since the run settles terminal and nothing else meters it then. The caller commits.
    """
    jobs.enqueue(db, "meter", run_id, group_key=f"run:{run_id}", wake=True)
    logger.warning("Run %s settles with its final usage sample missing", run_id)


def _stop_requested(run_id: uuid.UUID) -> RuntimeError | None:
    """The error to raise when the row is terminal or gone, or its job carries a cancel
    request, None when neither or the read failed.
    """
    try:
        with new_session() as db:
            status = db.scalar(select(Run.status).where(Run.id == run_id))
            job = jobs.open_job(db, "run", run_id)
    except Exception:
        logger.warning("Could not read the state of run %s", run_id, exc_info=True)
        return None
    if status is None or status in TERMINAL_STATUSES:
        return _SettledElsewhereError()
    if job is not None and job.cancel_requested:
        return _CancelledBeforeCreateError()
    return None


async def _best_effort_cancel(spec: RunSpec, backend: ComputeBackend) -> bool:
    """Ask the backend to stop the job, False when the stop is unconfirmed, the failure
    logged.

    True when the cancel came back, which `ComputeBackend.cancel` does only once the
    job is terminal, and a job the backend does not know is not running either.
    """
    try:
        await backend.cancel(str(spec.run_id), str(spec.workdir))
    except NotFoundError:
        return True
    except DomainError:
        logger.warning(
            "Best-effort cancel failed for run %s", spec.run_id, exc_info=True
        )
        return False
    return True


def _hand_over_stop(db: Session, run_id: uuid.UUID) -> None:
    """Open a `stop` job that retries the cancel and meters the job until it ends,
    since the run settles terminal and nothing else watches it then. The caller
    commits, in the transaction of the final sample, so no stop attempt samples
    against a total that sample has yet to raise.
    """
    jobs.enqueue(db, "stop", run_id, group_key=f"run:{run_id}", wake=True)
    logger.warning("Run %s settles with its job unconfirmed stopped", run_id)


class _Ending(Enum):
    """How an ending is carried out."""

    SETTLE = auto()
    # The worker is stopping, so no cancel, output settling or terminal write and the
    # job stays live for the adopter.
    SKIP_RELEASED = auto()
    # A fresh run settled before launch created anything to stop or settle.
    SKIP_NOTHING_CREATED = auto()


class _Phase(Enum):
    """How far the run got, which decides what an exception means."""

    PREPARE = auto()  # prepare, the pre-launch settled check
    LAUNCH = auto()  # from just before `launch`: a job may exist and be live
    MONITOR = auto()


@dataclass(frozen=True)
class _Outcome:
    """How the run ends, computed once and carried out by `_epilogue`."""

    status: RunStatus  # target of the run's one terminal transition
    exit_code: int | None = None
    reason: str | None = None
    stop_job: bool = (
        False  # the job may still be live, so cancel it before its outputs settle
    )
    from_job: bool = False  # backend-reported, so `started_at` is backfilled
    ending: _Ending = _Ending.SETTLE
    reraise: bool = False  # the caught exception propagates once the row is settled
    # A push could have happened (a fresh run reached `launch`, or the job was
    # adopted), so its outputs are settled.
    settle_outputs: bool = True
    # Set only for a job-reported ending.
    telemetry_missing: bool | None = None

    @classmethod
    def for_job(cls, result: MonitorResult) -> _Outcome:
        """The outcome for a job that has exited, or that a stop request gave up on
        without the job confirmed down, which then still needs a stop."""
        if result.cancel_requested:
            return cls(RunStatus.CANCELLED, stop_job=result.needs_stop)
        status = result.status
        missing = result.events_seen == 0 or result.schema_mismatch
        if status.exit_code == 0:
            return cls(
                RunStatus.COMPLETED,
                exit_code=0,
                from_job=True,
                telemetry_missing=missing,
                stop_job=result.needs_stop,
            )
        if status.exit_code is not None:
            reason = status.reason or REASON_NONZERO_EXIT.format(code=status.exit_code)
            return cls(
                RunStatus.FAILED,
                exit_code=status.exit_code,
                reason=reason,
                from_job=True,
                telemetry_missing=missing,
                stop_job=result.needs_stop,
            )
        return cls(
            RunStatus.FAILED,
            reason=REASON_PROCESS_DIED,
            from_job=True,
            telemetry_missing=missing,
            stop_job=result.needs_stop,
        )


def _outcome_for(exc: BaseException, *, phase: _Phase, adoption: bool) -> _Outcome:
    """The ending an exception at `phase` means, and whether it is re-raised.

    `_SettledElsewhereError`, `_CancelledBeforeCreateError`, `NotFoundError` and
    `_BackendUnreachableError` settle the run and everything else re-raises.
    """
    swallowed = isinstance(
        exc,
        (
            _SettledElsewhereError,
            _CancelledBeforeCreateError,
            NotFoundError,
            _BackendUnreachableError,
        ),
    )
    pushable = phase in (_Phase.LAUNCH, _Phase.MONITOR) and not isinstance(
        exc, _CancelledBeforeCreateError
    )
    return replace(
        _ending_for(exc, phase=phase, adoption=adoption),
        reraise=not swallowed,
        settle_outputs=pushable,
    )


def _ending_for(  # noqa: PLR0911 one flat mapping table, one return per ending
    exc: BaseException, *, phase: _Phase, adoption: bool
) -> _Outcome:
    """The status, reason and cleanup an exception at `phase` means.

    `WorkerStopping` leaves everything as it is, and any other non-`Exception` is
    CANCELLED.
    """
    if isinstance(exc, WorkerStopping):
        return _Outcome(RunStatus.CANCELLED, ending=_Ending.SKIP_RELEASED)
    may_be_live = phase in (_Phase.LAUNCH, _Phase.MONITOR)
    if isinstance(exc, _CancelledBeforeCreateError):
        return _Outcome(RunStatus.CANCELLED)
    if isinstance(exc, _SettledElsewhereError):
        if may_be_live:
            return _Outcome(RunStatus.CANCELLED, stop_job=True)
        return _Outcome(RunStatus.CANCELLED, ending=_Ending.SKIP_NOTHING_CREATED)
    if isinstance(exc, NotFoundError):
        return _Outcome(RunStatus.CRASHED, reason=REASON_JOB_UNKNOWN)
    if isinstance(exc, _BackendUnreachableError):
        # The epilogue cancels before it stamps, so a host still down leaves no cutoff.
        return _Outcome(
            RunStatus.CRASHED, reason=REASON_BACKEND_UNREACHABLE, stop_job=True
        )
    stop_job = may_be_live
    if not isinstance(exc, Exception):
        return _Outcome(RunStatus.CANCELLED, stop_job=stop_job)
    if isinstance(exc, PreparationError) or phase is _Phase.PREPARE:
        return _Outcome(RunStatus.FAILED, reason=REASON_PREPARATION_FAILED)
    if adoption:
        return _Outcome(
            RunStatus.FAILED, reason=REASON_ADOPTION_FAILED, stop_job=stop_job
        )
    if isinstance(exc, DomainError) and not isinstance(exc, UnavailableError):
        # An unavailable detail may carry paths, so only the other kinds' details
        # become the reason.
        return _Outcome(RunStatus.FAILED, reason=exc.detail, stop_job=stop_job)
    return _Outcome(RunStatus.FAILED, reason=REASON_SUBMIT_FAILED, stop_job=stop_job)


def _convert_outputs(spec: RunSpec) -> None:
    """Convert the network files the run left in the hub workdir before it settles,
    logging a failure and settling regardless.
    """
    try:
        # Detached before converting: no connection is held for minutes.
        with new_session() as db:
            run = db.get(Run, spec.run_id)
            if run is None:
                return
            project = run.project
            db.expunge_all()
        reconcile(project, run=run)
    except Exception:
        logger.warning(
            "Converting networks for run %s failed",
            spec.run_id,
            exc_info=True,
        )


def _workdir_evidence(spec: RunSpec) -> Evidence | None:
    """The verify evidence of a study run that wrote into the hub workdir, None for
    a run that is not a study run or when reading the workdir fails.

    Taken while the run job still holds the project, so no later run's files stand
    in for this one's.
    """
    try:
        # Detached before hashing: no connection is held while networks are read.
        with new_session() as db:
            study_run = db.get(StudyRun, spec.run_id)
            run = db.get(Run, spec.run_id)
            if study_run is None or run is None:
                return None
            project = run.project
            verify = list(study_run.verify or [])
            db.expunge_all()
        return workdir_evidence(project, verify)
    except Exception:
        logger.warning(
            "Recording verify evidence for run %s failed", spec.run_id, exc_info=True
        )
        return None


async def _deliver_proposal(
    spec: RunSpec, backend: ComputeBackend
) -> ProposalState | Literal["held"]:
    """Deliver the site's proposal and settle the hub's view of a delivered one.

    Any error reads as pending, so the `proposal` job retries it. A delivered proposal
    whose sync is held reads as held, so the `proposal` job settles it later.
    """
    try:
        state = await backend.deliver_proposal(str(spec.run_id), str(spec.workdir))
    except Exception:
        logger.warning(
            "Delivering run %s's proposal failed", spec.run_id, exc_info=True
        )
        return "pending"
    if state == "delivered":
        try:
            if not await asyncio.to_thread(settle_run_version, spec.run_id):
                return "held"
        except Exception:
            logger.warning(
                "Settling run %s's version failed", spec.run_id, exc_info=True
            )
    return state


async def finalize(
    spec: RunSpec, backend: ComputeBackend, outcome: _Outcome
) -> RunStatus | None:
    """Settle the run's outputs, then write the terminal and fire the callback.

    The one terminal writer of the run body, through a guarded `transition` so only the
    winner's callback fires. Returns the row's settled status, None if it vanished.

    Whenever `outcome.settle_outputs` is set the run stays RUNNING while its outputs
    settle: a store-mode run delivers its site's proposal, any other converts the
    networks in the hub workdir and, as a completed study run, records the verify
    evidence it left there.
    """
    proposal: ProposalState | Literal["held"] | None = None
    if outcome.settle_outputs and spec.store_mode:
        proposal = await _deliver_proposal(spec, backend)
    elif outcome.settle_outputs:
        await asyncio.to_thread(_convert_outputs, spec)
    evidence: Evidence | None = None
    if (
        outcome.settle_outputs
        and not spec.store_mode
        and outcome.status is RunStatus.COMPLETED
    ):
        evidence = await asyncio.to_thread(_workdir_evidence, spec)

    with stop_deferred():
        with new_session() as db:
            run = db.get(Run, spec.run_id)
            if run is None:
                return None
            if (
                evidence is not None
                and (study_run := db.get(StudyRun, spec.run_id)) is not None
            ):
                study_run.verify_evidence = evidence
            won = transition(
                db,
                spec.run_id,
                outcome.status,
                reason=outcome.reason,
                exit_code=outcome.exit_code,
                backfill_started=outcome.from_job,
                # A pending proposal or a held sync leaves the run's networks off the
                # hub, so the `proposal` job settles the study once they land.
                settle=proposal not in ("pending", "held"),
            )
            if (
                outcome.telemetry_missing is not None
                and run.status is not RunStatus.CANCELLED
            ):
                run.telemetry_missing = outcome.telemetry_missing
            # In the terminal's transaction, also when `won` is None as the workdir
            # changed all the same.
            if not spec.store_mode:
                request_publish(db, run.project_id, cause="run", run_id=spec.run_id)
            elif proposal in ("pending", "held"):
                if proposal == "pending":
                    run.published = False
                jobs.enqueue(
                    db,
                    "proposal",
                    spec.run_id,
                    group_key=f"project:{run.project_id}",
                    wake=True,
                )
            db.commit()
            settled = run.status
            pending = won.callback if won else None
        send_pending(pending)
        _gate.settled = True
    if settings.store_bucket_enabled:
        await _store_log(spec)
    return settled


async def _store_log(spec: RunSpec) -> None:
    """Keep the console log in the bucket; a failure leaves the run as it is."""
    try:
        await asyncio.to_thread(store_run_log, spec.run_id)
    except Exception:
        logger.warning(
            "Run %s: storing its console log failed", spec.run_id, exc_info=True
        )


async def _epilogue(
    spec: RunSpec,
    backend: ComputeBackend,
    outcome: _Outcome,
    timing: Timing,
) -> RunStatus | None:
    """Carry out an ending by stopping the job if needed, settling outputs and writing
    the terminal.

    The stop runs before outputs settle since `ComputeBackend.cancel` blocks until the
    job is terminal.
    """
    if outcome.ending is not _Ending.SETTLE:
        return None
    stopped = not outcome.stop_job or await _best_effort_cancel(spec, backend)
    sampled = True
    # Before `finalize`, whose output settling and teardown outlive what the final
    # sample reads.
    with new_session() as db:
        run = db.get(Run, spec.run_id)
        if run is not None:
            # A failed cancel leaves the VM unconfirmed down, so the final sample
            # meters up to now without a cutoff an adopter could not move.
            if stopped:
                _stamp_stop(db, run, timing)
            try:
                sampled = await _record_usage(
                    db,
                    run,
                    backend,
                    spec,
                    timing=timing,
                    final=True,
                )
            except (WorkerStopping, asyncio.CancelledError):
                # SIGTERM surfaces as CancelledError, and a row settled elsewhere is
                # skipped on adoption, so the stop job must commit first.
                if not stopped:
                    db.rollback()
                    with stop_deferred():
                        _hand_over_stop(db, spec.run_id)
                        db.commit()
                raise
        if not stopped:
            _hand_over_stop(db, spec.run_id)
        elif not sampled:
            _hand_over_meter(db, spec.run_id)
        db.commit()
        if outcome.status is RunStatus.CANCELLED and outcome.reason is None:
            job = jobs.open_job(db, "run", spec.run_id)
            if job is not None and job.cancel_reason is not None:
                outcome = replace(outcome, reason=job.cancel_reason)
    return await finalize(spec, backend, outcome)


async def _supervise(
    spec: RunSpec, backend: ComputeBackend, *, adoption: bool, timing: Timing
) -> RunStatus | None:
    """The run body once the spec is loaded and the backend resolved, a fresh launch or
    a monitor resumed over a job a dead worker created.

    The ending is computed once as an `_Outcome` and `_epilogue` carries it out once,
    `WorkerStopping` skipping it. Returns the row's settled status, None when nothing
    was written, and raises `WorkflowFailedError` when the row settles FAILED or
    CRASHED.
    """
    phase = _Phase.MONITOR if adoption else _Phase.PREPARE
    exc: BaseException | None = None
    meter = _MeterState()
    spec = dataclasses.replace(
        spec, store_mode=_store_mode(shares_storage=backend.shares_storage)
    )
    try:
        if adoption:
            result = await monitor(
                spec,
                backend,
                console_offset=storage.console_size(spec.run_id),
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
        backend = _resolve_backend(spec.backend_id)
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


def _restore_workdir(run_id: uuid.UUID, *, eager: bool, store_mode: bool) -> bool:
    """Rebuild a cold or stale workdir, reporting progress as run events, False when
    the store could not be read."""
    with new_session() as db:
        run = db.get(Run, run_id)
        if run is None:
            return True
        project_id = run.project_id
        unpublished = run.project is not None and (
            run.project.snapshot_version is None
            or db.scalar(
                select(StorePublishRequest.id)
                .where(StorePublishRequest.project_id == project_id)
                .limit(1)
            )
            is not None
        )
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
        if store_mode and (unpublished or not settings.store_bucket_enabled):
            # So agent edits and uploads reach the version the cluster materialises.
            publish_project(project_id)
        ensure_current(project_id, progress=progress, own_run=run_id, eager=eager)
    except Exception:
        logger.exception("Restoring the workdir failed", extra={"run_id": str(run_id)})
        with stop_deferred():
            with new_session() as db:
                won = transition(
                    db, run_id, RunStatus.FAILED, reason=REASON_WORKDIR_UNAVAILABLE
                )
                jobs.mark_done(db, "run", run_id)
                db.commit()
                pending = won.callback if won else None
            send_pending(pending)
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
    """Whether the run's backend works in the hub's own workdir, True when it cannot be
    resolved, which `execute_run` reports."""
    try:
        with new_session() as db:
            run = db.get(Run, run_id)
            backend_id = None if run is None else run.backend_id
        if backend_id is None:
            return True
        return _resolve_backend(backend_id).shares_storage
    except (RunNotFoundError, UnavailableError):
        return True


def entry(run_id: uuid.UUID) -> int:
    """The `run` child: close a settled run, give up past the cap, else run it."""
    with new_session() as db:
        run = db.get(Run, run_id)
        status = None if run is None else run.status
        if status is None or status in TERMINAL_STATUSES:
            jobs.mark_done(db, "run", run_id)
            db.commit()
            return 0
    attempts = open_attempts("run", run_id)
    if attempts > RUN_ATTEMPTS_CAP:
        logger.warning("Run gave up after %d attempts", attempts)
        with stop_deferred():
            with new_session() as db:
                won = transition(
                    db, run_id, RunStatus.CRASHED, reason=REASON_WORKER_LOST
                )
                jobs.mark_done(db, "run", run_id)
                db.commit()
                pending = won.callback if won else None
            send_pending(pending)
        return 0
    # An adopted run is already writing the workdir, which a rebuild would wipe.
    if status is not RunStatus.RUNNING:
        shares_storage = _shares_storage(run_id)
        if not _restore_workdir(
            run_id,
            eager=shares_storage,
            store_mode=_store_mode(shares_storage=shares_storage),
        ):
            return 0
    # A FAILED or CRASHED row is settled, which is this job's outcome.
    with contextlib.suppress(WorkflowFailedError):
        asyncio.run(_execute(run_id, adoption=status is RunStatus.RUNNING))
    return 0


__all__ = [
    "LAUNCH_ATTEMPTS",
    "TAIL_LIMIT",
    "MonitorResult",
    "PreparationError",
    "RunNotFoundError",
    "RunSpec",
    "WorkerStopping",
    "WorkflowFailedError",
    "deliver_stop",
    "entry",
    "execute_run",
    "finalize",
    "launch",
    "monitor",
    "prepare",
    "request_stop",
    "stop_deferred",
]
