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
    UnprocessableError,
)
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import Run, RunStatus
from pypsa_app.backend.services.projects.history import commit_pending
from pypsa_app.backend.services.runs import console
from pypsa_app.backend.services.runs.compute import BackendBusyError
from pypsa_app.backend.services.runs.status import (
    TERMINAL_STATUSES,
    apply_backend_status,
    transition,
)
from pypsa_app.backend.services.runs.tokens import mint_run_token
from pypsa_app.backend.services.store.snapshots import current_commit
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.git import checkout_commit
from pypsa_app.backend.workdir.paths import (
    KATALOG_DIR,
    exclude_app_dir,
    has_workflow,
    is_checkout,
    run_config_path,
    run_record_path,
)
from pypsa_app.backend.workdir.record import RECORD_SUFFIX
from pypsa_app.backend.workdir.tree import write_app_text
from pypsa_app.worker.jobs._runspec import RunNotFoundError, RunSpec, _spec_from
from pypsa_app.worker.jobs._stopping import _read_stop_request, _StopRequest
from pypsa_app.worker.jobs.run._outcome import (
    CommitFailedError,
    GitUnreadableError,
    PreparationError,
    _CancelledBeforeCreateError,
    _CancelledMaybeLiveError,
    _SettledElsewhereError,
)
from pypsa_app.worker.timing import REAL, Timing
from runner import JobCreate, SiteStore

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


def _checkout_commit(spec: RunSpec) -> str | None:
    """Return the workdir's latest commit, None before its first one."""
    try:
        return checkout_commit(spec.workdir, spec.history_ref)
    except UnprocessableError as exc:
        raise GitUnreadableError(exc.detail) from exc


def _put_run_folder_back(run_id: uuid.UUID) -> None:
    """Write the run's config and record as dispatched.

    Code in the project's VM can edit or delete them while the run is queued.
    """
    with new_session() as db:
        run = db.get(Run, run_id)
        if run is None or not has_workflow(run.project):
            return
        for path, text in (
            (run_config_path(run_id), run.config_snapshot),
            (run_record_path(run_id), run.record_snapshot),
        ):
            if text is not None:
                write_app_text(run.project, path, text)


def _read_commit(spec: RunSpec) -> str | None:
    """Return the commit of the tree the run executes.

    In a shared workdir the run's config and record are put back and what changed
    until now is committed first, so the run is of that commit.
    """
    if spec.store_mode:
        with new_session() as db:
            return current_commit(db, spec.project_id)
    # Ahead of the commit, so an unreadable `.git` is named as the reason.
    _checkout_commit(spec)
    _put_run_folder_back(spec.run_id)
    try:
        commit_pending(spec.project_id, user_id=spec.user_id)
    except Exception as exc:
        raise CommitFailedError(exc) from exc
    return _checkout_commit(spec)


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
        site_store=(
            SiteStore(
                project_id=str(spec.project_id),
                exclude=settings.store.exclude_patterns,
                lazy=[f"*{RECORD_SUFFIX}", KATALOG_DIR],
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
    """Validate the project's workflow checkout is there, and leave it ready to execute.

    A run that finds no checkout fails preparation, dispatch fills the project first.
    A registered project's directory runs as-is.
    """
    if not is_checkout(spec.workdir):
        # Raises for a damaged `.git`, so the reason names it.
        _checkout_commit(spec)
        if spec.in_place:
            msg = f"project directory is not a git repository: {spec.workdir}"
        else:
            msg = f"project workdir {spec.workdir} has no workflow checkout"
        raise PreparationError(msg)
    exclude_app_dir(spec.workdir)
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
    or cancelled. An `UnavailableError` is retried `LAUNCH_ATTEMPTS` times before it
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
    while True:
        try:
            # Ahead of `create` so an install of minutes stays out of the billed span.
            await backend.ensure_env(str(spec.workdir))
            if launched_at is None:
                # After the install, during which the tree may move on. Kept with the
                # stamp, as a lost reply may hide a launched job.
                commit = await asyncio.to_thread(_read_commit, spec)
                launched_at = timing.now()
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
