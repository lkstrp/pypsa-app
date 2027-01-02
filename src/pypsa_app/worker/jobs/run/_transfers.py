"""What a run does with its files, one unit per transfer kind."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol, TypedDict, override

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import Run, RunDelivery, RunTransfer, StudyRun
from pypsa_app.backend.services.networks.reconcile import reconcile, settle_run_version
from pypsa_app.backend.services.projects.history import commit_pending
from pypsa_app.backend.services.projects.publish import request_publish
from pypsa_app.backend.services.runs.delivery import (
    deliver_run,
    drop_finished_records,
)
from pypsa_app.backend.services.store.snapshots import current_commit
from pypsa_app.backend.services.store.verify_evidence import Evidence, workdir_evidence
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.git import checkout_commit
from pypsa_app.backend.workdir.manifest import (
    RECORD_SUFFIX,
)
from pypsa_app.backend.workdir.paths import (
    KATALOG_DIR,
    folder_present,
    run_config_path,
    run_record_path,
)
from pypsa_app.backend.workdir.tree import write_app_text
from pypsa_app.worker.jobs.run._outcome import CommitFailedError, GitUnreadableError
from runner import FolderSend, SiteStore

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.runs.compute import ComputeBackend
    from pypsa_app.worker.jobs._runspec import RunSpec

logger = logging.getLogger(__name__)


class JobFields(TypedDict):
    """The `JobCreate` values that depend on the transfer."""

    site_store: SiteStore | None
    folder: FolderSend | None


@dataclass(frozen=True)
class Results:
    """What bringing a run's results home left to do."""

    # `pending` and `held` leave the run's networks off the hub.
    state: Literal["settled", "pending", "held"] = "settled"
    evidence: Evidence | None = None


class TransferUnit(Protocol):
    def before_launch(self, spec: RunSpec) -> str | None:
        """Prepare the folder and return the commit the run is of."""

    def job_fields(self, spec: RunSpec) -> JobFields: ...

    async def bring_home(
        self, spec: RunSpec, backend: ComputeBackend, *, completed: bool
    ) -> Results: ...

    def write_with_terminal(self, db: Session, run: Run, results: Results) -> None:
        """Write what goes into the terminal's transaction."""


def _checkout_commit(spec: RunSpec) -> str | None:
    """Return the workdir's latest commit, None before its first one."""
    try:
        return checkout_commit(
            spec.workdir, spec.history_ref, follow_gitfile=spec.in_place
        )
    except UnprocessableError as exc:
        raise GitUnreadableError(exc.detail) from exc


def _put_run_folder_back(run_id: uuid.UUID) -> None:
    """Write the run's config and record as dispatched.

    Code in the project's VM can edit or delete them while the run is queued.
    """
    with new_session() as db:
        run = db.get(Run, run_id)
        if run is None or not folder_present(run.project):
            return
        for path, text in (
            (run_config_path(run_id), run.config_snapshot),
            (run_record_path(run_id), run.record_snapshot),
        ):
            if text is not None:
                write_app_text(run.project, path, text)


def _commit_folder_of(spec: RunSpec) -> str | None:
    """Put the run's config and record back and commit what changed until now."""
    # Ahead of the commit, so an unreadable `.git` is named as the reason.
    _checkout_commit(spec)
    _put_run_folder_back(spec.run_id)
    try:
        commit_pending(spec.project_id, user_id=spec.user_id)
    except Exception as exc:
        raise CommitFailedError(exc) from exc
    return _checkout_commit(spec)


def _convert_outputs(spec: RunSpec) -> None:
    """Convert the network files the run left in the hub workdir before it settles.

    A failure is logged and settling goes on regardless.
    """
    try:
        # Detached before converting, so no connection is held for minutes.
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
    """Return the verify evidence of a study run that wrote into the hub workdir.

    None for a run that is not a study run or when reading the workdir fails.

    Taken while the run job still holds the project, so no later run's files stand
    in for this one's.
    """
    try:
        # Detached before hashing, so no connection is held while networks are read.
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


def _retry_later(db: Session, run: Run, results: Results) -> None:
    """Mark a pending run and enqueue the job that finishes bringing it home."""
    if results.state == "settled":
        return
    if results.state == "pending":
        run.delivery = RunDelivery.PENDING
    queue.enqueue(
        db,
        "delivery",
        run.id,
        group_key=f"project:{run.project_id}",
        wake=True,
    )


class _InPlace(TransferUnit):
    """The run works in the hub's own workdir."""

    @override
    def before_launch(self, spec: RunSpec) -> str | None:
        return _commit_folder_of(spec)

    @override
    def job_fields(self, spec: RunSpec) -> JobFields:
        return JobFields(site_store=None, folder=None)

    @override
    async def bring_home(
        self, spec: RunSpec, backend: ComputeBackend, *, completed: bool
    ) -> Results:
        await asyncio.to_thread(_convert_outputs, spec)
        if not completed:
            return Results()
        return Results(evidence=await asyncio.to_thread(_workdir_evidence, spec))

    @override
    def write_with_terminal(self, db: Session, run: Run, results: Results) -> None:
        if (
            results.evidence is not None
            and (study_run := db.get(StudyRun, run.id)) is not None
        ):
            study_run.verify_evidence = results.evidence
        # Also when the transition lost, as the workdir changed all the same.
        request_publish(db, run.project_id, cause="run", run_id=run.id)


class _Bucket(TransferUnit):
    """The run works on a copy of the current snapshot and proposes what changed."""

    @override
    def before_launch(self, spec: RunSpec) -> str | None:
        with new_session() as db:
            return current_commit(db, spec.project_id)

    @override
    def job_fields(self, spec: RunSpec) -> JobFields:
        return JobFields(
            site_store=SiteStore(
                project_id=str(spec.project_id),
                exclude=settings.store.exclude_patterns,
                lazy=[f"*{RECORD_SUFFIX}", KATALOG_DIR],
            ),
            folder=None,
        )

    @override
    async def bring_home(
        self, spec: RunSpec, backend: ComputeBackend, *, completed: bool
    ) -> Results:
        """Deliver the site's proposal and settle the hub's view of a delivered one.

        Any error reads as pending, so the `delivery` job retries it. A delivered
        proposal whose sync is held reads as held, so the `delivery` job settles it
        later.
        """
        try:
            state = await backend.deliver_results(str(spec.run_id), str(spec.workdir))
        except Exception:
            logger.warning(
                "Delivering run %s's proposal failed", spec.run_id, exc_info=True
            )
            return Results("pending")
        if state == "delivered":
            try:
                if not await asyncio.to_thread(settle_run_version, spec.run_id):
                    return Results("held")
            except Exception:
                logger.warning(
                    "Settling run %s's version failed", spec.run_id, exc_info=True
                )
        return Results("pending" if state == "pending" else "settled")

    @override
    def write_with_terminal(self, db: Session, run: Run, results: Results) -> None:
        _retry_later(db, run, results)


class _Rsync(TransferUnit):
    """The run's folder is sent to the cluster and what it changed comes back."""

    @override
    def before_launch(self, spec: RunSpec) -> str | None:
        drop_finished_records(spec.workdir)
        # Ahead of the writes, so an unreadable `.git` is named as the reason.
        commit = _checkout_commit(spec)
        _put_run_folder_back(spec.run_id)
        # The send commits the folder. This one stands where it reports none.
        return commit

    @override
    def job_fields(self, spec: RunSpec) -> JobFields:
        return JobFields(
            site_store=None,
            folder=FolderSend(
                exclude=[
                    *settings.store.exclude_patterns,
                    f"*{RECORD_SUFFIX}",
                    KATALOG_DIR,
                ],
                retrieved=spec.retrieved,
            ),
        )

    @override
    async def bring_home(
        self, spec: RunSpec, backend: ComputeBackend, *, completed: bool
    ) -> Results:
        delivered = await deliver_run(spec.run_id, backend)
        return Results("settled" if delivered else "pending")

    @override
    def write_with_terminal(self, db: Session, run: Run, results: Results) -> None:
        _retry_later(db, run, results)


_UNITS: dict[RunTransfer, TransferUnit] = {
    RunTransfer.IN_PLACE: _InPlace(),
    RunTransfer.BUCKET: _Bucket(),
    RunTransfer.RSYNC: _Rsync(),
}


def unit_of(transfer: RunTransfer | None) -> TransferUnit:
    """Return the unit of a run's transfer, which `_supervise` chooses before use."""
    if transfer is None:
        msg = "the run's transfer is not chosen yet"
        raise ValueError(msg)
    return _UNITS[transfer]
