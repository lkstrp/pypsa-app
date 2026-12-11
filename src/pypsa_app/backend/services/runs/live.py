"""The run guard: a project's live run and the workdir-write refusal."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import sqlalchemy as sa

from pypsa_app.backend.database import db_now
from pypsa_app.backend.errors import ConflictError, PublishPendingError
from pypsa_app.backend.models import Job, Run, RunStatus
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project


def run_label(run: Run) -> str:
    """A client-safe name for a run: its configfile, never an absolute path.

    A registered project stores its directory in ``Run.workflow``, so an
    absolute value falls back to a neutral label.
    """
    if run.configfile:
        return run.configfile
    if run.workflow.startswith("/"):
        return "workflow"
    return run.workflow


class RunInProgressError(ConflictError):
    """A workdir write was refused while a run is live on the project."""

    def __init__(self, run: Run) -> None:
        self.run_id = run.id
        super().__init__(
            f"run {run.id} ({run_label(run)}) is {run.status.value} "
            "on this project; workdir edits are refused until it finishes "
            "or is cancelled"
        )

    def extras(self) -> dict[str, Any]:
        """The blocking run's id."""
        return {"run_id": str(self.run_id)}


def live_run(db: Session, project: Project) -> Run | None:
    """The oldest QUEUED or RUNNING run on the project, if any."""
    return db.scalars(
        sa.select(Run)
        .where(
            Run.project_id == project.id,
            Run.status.in_((RunStatus.QUEUED, RunStatus.RUNNING)),
        )
        .order_by(Run.created_at.asc())
        .limit(1)
    ).first()


def started_run(db: Session, project: Project) -> Run | None:
    """The oldest live run that has started: RUNNING, or QUEUED with a live claim.

    A QUEUED run whose run job is unclaimed or whose claim lapsed is only waiting
    behind a proposal and has touched nothing yet.
    """
    claimed = (
        sa.select(Job.id)
        .where(Job.kind == "run", Job.ref_id == Run.id, Job.claimed_by.is_not(None))
        .where(Job.done_at.is_(None), Job.lease_until > db_now())
        .exists()
    )
    return db.scalars(
        sa.select(Run)
        .where(
            Run.project_id == project.id,
            sa.or_(
                Run.status == RunStatus.RUNNING,
                sa.and_(Run.status == RunStatus.QUEUED, claimed),
            ),
        )
        .order_by(Run.created_at.asc())
        .limit(1)
    ).first()


def current_run_id(db: Session, project: Project) -> str | None:
    """The id of the oldest live run on the project, as a string, if any."""
    run = live_run(db, project)
    return None if run is None else str(run.id)


def publish_pending(db: Session, project: Project) -> bool:
    """Whether an earlier run's proposal still has to reach the project's snapshot.

    Without a bucket that is a run whose proposal is not delivered (`published` is
    false), or whose `proposal` job is still open: the job settles the run only
    after delivery, and settling rebuilds the workdir, so nothing written meanwhile
    would be kept. With a bucket nothing is pending.
    """
    return _pending_run(db, project) is not None


def _pending_run(db: Session, project: Project) -> uuid.UUID | None:
    if settings.store_bucket_enabled:
        return None
    unpublished = db.scalar(
        sa.select(Run.id)
        .where(Run.project_id == project.id, Run.published.is_(False))
        .order_by(Run.created_at)
        .limit(1)
    )
    if unpublished is not None:
        return unpublished
    return db.scalar(
        sa.select(Run.id)
        .join(Job, sa.and_(Job.ref_id == Run.id, Job.kind == "proposal"))
        .where(Run.project_id == project.id, Job.done_at.is_(None))
        .order_by(Run.created_at)
        .limit(1)
    )


def require_workdir_writable(db: Session, project: Project) -> None:
    """Refuse a workdir write while a run is live or its proposal is pending."""
    run = live_run(db, project)
    if run is not None:
        raise RunInProgressError(run)
    pending = _pending_run(db, project)
    if pending is not None:
        msg = "an earlier run's changes are not published yet, try again shortly"
        raise PublishPendingError(msg, pending)
