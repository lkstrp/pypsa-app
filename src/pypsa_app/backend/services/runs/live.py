"""The run guard: a project's live run and the workdir-write refusal."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import sqlalchemy as sa

from pypsa_app.backend.errors import ConflictError, ErrorCode, PublishPendingError
from pypsa_app.backend.models import Project, Run, RunStatus
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def run_label(run: Run) -> str:
    """Return a client-safe name for a run, as `label_for` derives it."""
    return label_for(run.configfile, run.workflow)


def label_for(configfile: str | None, workflow: str) -> str:
    """Return a client-safe name: the configfile, never an absolute path.

    A registered project stores its directory in ``Run.workflow``, so an
    absolute value falls back to a neutral label.
    """
    if configfile:
        return configfile
    if workflow.startswith("/"):
        return "workflow"
    return workflow


class RunInProgressError(ConflictError):
    """A workdir write was refused while a run is live on the project."""

    code = ErrorCode.RUN_IN_PROGRESS

    def __init__(self, run: Run) -> None:
        self.run_id = run.id
        super().__init__(
            f"run {run.id} ({run_label(run)}) is {run.status.value} "
            "on this project; workdir edits are refused until it finishes "
            "or is cancelled"
        )

    def extras(self) -> dict[str, Any]:
        """Return the blocking run's id."""
        return {"run_id": str(self.run_id)}


def live_run(db: Session, project: Project) -> Run | None:
    """Return the oldest QUEUED or RUNNING run on the project, if any."""
    return db.scalars(
        sa.select(Run)
        .where(
            Run.project_id == project.id,
            Run.status.in_((RunStatus.QUEUED, RunStatus.RUNNING)),
        )
        .order_by(Run.created_at.asc())
        .limit(1)
    ).first()


def current_run_id(db: Session, project: Project) -> str | None:
    """Return the id of the oldest live run on the project, as a string, if any."""
    run = live_run(db, project)
    return None if run is None else str(run.id)


def require_workdir_writable(db: Session, project: Project) -> None:
    """Refuse a workdir write while a run is live on the project.

    Without a bucket a run whose proposal is still being delivered (`published` is
    false) also refuses it: settling that proposal rebuilds the workdir, and nothing
    marks an upload made meanwhile as unpublished. The flag clears once the proposal
    is delivered or the backend reports there is none.
    """
    run = live_run(db, project)
    if run is not None:
        raise RunInProgressError(run)
    if settings.store_bucket_enabled:
        return
    pending = db.scalar(
        sa.select(Run.id)
        .where(Run.project_id == project.id, Run.published.is_(False))
        .order_by(Run.created_at)
        .limit(1)
    )
    if pending is not None:
        msg = "an earlier run's changes are not published yet, try again shortly"
        raise PublishPendingError(msg, pending)


def hold_off_runs(db: Session, project: Project) -> None:
    """Refuse a live run and keep a new one out until the transaction ends."""
    # A run is inserted under this row lock.
    db.scalar(sa.select(Project.id).where(Project.id == project.id).with_for_update())
    try:
        require_workdir_writable(db, project)
    except ConflictError:
        db.rollback()
        raise
