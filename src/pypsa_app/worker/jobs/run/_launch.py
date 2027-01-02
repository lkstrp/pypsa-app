"""Launching a run: loading its spec, minting its store token and creating the job."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import (
    DomainError,
    NotFoundError,
    UnavailableError,
)
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import Run, RunStatus, RunTransfer
from pypsa_app.backend.services.runs import console
from pypsa_app.backend.services.runs.access import may_launch
from pypsa_app.backend.services.runs.compute import BackendBusyError
from pypsa_app.backend.services.runs.status import (
    REASON_ACCESS_LOST,
    TERMINAL_STATUSES,
    apply_backend_status,
    transition,
)
from pypsa_app.backend.services.runs.tokens import mint_run_token
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.paths import (
    exclude_app_dir,
    is_checkout,
)
from pypsa_app.worker.jobs._runspec import RunNotFoundError, RunSpec, _spec_from
from pypsa_app.worker.jobs._stopping import _read_stop_request, _StopRequest
from pypsa_app.worker.jobs.attempts import open_attempts
from pypsa_app.worker.jobs.run._outcome import (
    PreparationError,
    _CancelledBeforeCreateError,
    _CancelledMaybeLiveError,
    _SettledElsewhereError,
)
from pypsa_app.worker.jobs.run._transfers import _checkout_commit, unit_of
from pypsa_app.worker.timing import REAL, Timing
from runner import JobCreate

if TYPE_CHECKING:
    import uuid
    from datetime import datetime

    from pypsa_app.backend.services.runs.compute import ComputeBackend
    from runner import JobStatusResponse

logger = logging.getLogger(__name__)


# `UnavailableError` retries `launch` makes after the first attempt.
LAUNCH_ATTEMPTS = 3


def _load_spec(run_id: uuid.UUID) -> RunSpec:
    """Read the run row once, closing the job when the row is gone."""
    with new_session() as db:
        run = db.get(Run, run_id)
        if run is not None:
            return _spec_from(run)
        queue.mark_done(db, "run", run_id)
        db.commit()
    msg = f"no run row for job {run_id}"
    raise RunNotFoundError(msg)


def _record_transfer(run_id: uuid.UUID, transfer: RunTransfer | None) -> None:
    with new_session() as db:
        db.get_one(Run, run_id).transfer = transfer
        db.commit()


def _job_create(spec: RunSpec, git_sha: str | None) -> JobCreate:
    return JobCreate(
        git_sha=git_sha,
        workdir_path=str(spec.workdir),
        configfile=spec.configfile,
        snakemake_args=spec.snakemake_args,
        max_duration_seconds=settings.runs.max_duration,
        keep=spec.keep,
        store_host=settings.store_host,
        store_token=spec.store_token,
        **unit_of(spec.transfer).job_fields(spec),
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
    """Validate the project's workflow checkout is there, and leave it ready to execute.

    A run that finds no checkout fails preparation, dispatch fills the project first.
    A registered project's directory runs as-is.
    """
    # Raises for a damaged `.git`, so the reason names it.
    _checkout_commit(spec)
    if not is_checkout(spec.workdir, follow_gitfile=spec.in_place):
        if spec.in_place:
            msg = f"project directory is not a git repository: {spec.workdir}"
        else:
            msg = f"project workdir {spec.workdir} has no workflow checkout"
        raise PreparationError(msg)
    exclude_app_dir(spec.workdir, follow_gitfile=spec.in_place)
    # A stale log from an earlier attempt must not be appended to, since monitor
    # tails console output from offset 0.
    console.reset(spec.run_id)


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
    or cancelled. A run whose user may no longer launch it is cancelled before
    `create`. An `UnavailableError` is retried `LAUNCH_ATTEMPTS` times before it
    propagates. Settling or cancelling the run also ends that retry, and the ending
    stops the job, since a lost reply may hide a spawned VM. The stamp is that of the
    first attempt that may have created the VM, so an `UnavailableError` keeps it, while
    a `BackendBusyError` created nothing and resets it. The billed span therefore
    includes, for up to `LAUNCH_ATTEMPTS` failed creates, the full elapsed time of
    each failed request, its `launch_retry_seconds` sleep and the `ensure_env`
    re-check that follows it. That time has no fixed bound: the exec host's read
    timeout applies per read, not per request, and `ensure_env` has none.
    """
    retries = 0
    launched_at: datetime | None = None
    commit: str | None = None
    # Ahead of any failure, as delivery and the stop job read it off the row.
    await asyncio.to_thread(_record_transfer, spec.run_id, spec.transfer)
    while True:
        try:
            # Ahead of `create` so an install of minutes stays out of the billed span.
            await backend.ensure_env(str(spec.workdir))
            if launched_at is None:
                # After the install, during which the tree may move on. Kept with the
                # stamp, as a lost reply may hide a launched job.
                commit = await asyncio.to_thread(
                    unit_of(spec.transfer).before_launch, spec
                )
                launched_at = timing.now()
            # On every turn, as an install or a busy host can take arbitrarily long.
            await asyncio.to_thread(
                _refuse_lost_access, spec.run_id, maybe_live=retries > 0
            )
            status, created = await backend.create(
                str(spec.run_id), _job_create(spec, commit)
            )
        except BackendBusyError as exc:
            # Nothing was launched, so the next attempt commits and reads again too.
            launched_at = None
            _raise_if_stopped(spec.run_id, exc)
            await timing.sleep(timing.busy_poll_seconds)
        except UnavailableError as exc:
            _raise_if_stopped(spec.run_id, exc, maybe_live=True)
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


def _refuse_lost_access(run_id: uuid.UUID, *, maybe_live: bool) -> None:
    """Flag the job and raise when the run's user may no longer launch it.

    A gone or settled row is left to the stop check. The error is raised directly, as
    reading the flag back can fail silently.
    """
    with new_session() as db:
        run = db.get(Run, run_id)
        if run is None or run.status in TERMINAL_STATUSES or may_launch(db, run):
            return
        queue.request_cancel(db, "run", run_id, reason=REASON_ACCESS_LOST)
        db.commit()
    # An earlier worker's attempt may have created the job.
    if maybe_live or open_attempts("run", run_id) > 1:
        raise _CancelledMaybeLiveError
    raise _CancelledBeforeCreateError


def _raise_if_stopped(
    run_id: uuid.UUID, cause: Exception, *, maybe_live: bool = False
) -> None:
    """Raise what `_stop_requested` returns, chained from `cause`."""
    if (stop := _stop_requested(run_id, maybe_live=maybe_live)) is not None:
        raise stop from cause


def _stop_requested(
    run_id: uuid.UUID, *, maybe_live: bool = False
) -> RuntimeError | None:
    """Return the error to raise when the run should stop.

    That is when the row is terminal or gone, or its job carries a cancel
    request. None when neither or the read failed. `maybe_live` says an earlier
    `create` may have left a job behind, so a cancelled run still needs a stop.
    """
    match _read_stop_request(run_id):
        case _StopRequest.SETTLED:
            return _SettledElsewhereError()
        case _StopRequest.CANCELLED:
            if maybe_live:
                return _CancelledMaybeLiveError()
            return _CancelledBeforeCreateError()
    return None
