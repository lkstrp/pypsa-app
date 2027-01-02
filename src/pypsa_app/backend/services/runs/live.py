"""The run guard: a project's live run and the workdir-write refusal."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import sqlalchemy as sa

from pypsa_app.backend.errors import ConflictError, ErrorCode
from pypsa_app.backend.models import Project, Run, RunStatus

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.orm import Session


def run_label(run: Run) -> str:
    """Return a client-safe name for a run, as `label_for` derives it."""
    return label_for(run.configfile, run.workflow)


def label_for(configfile: str | None, workflow: str) -> str:
    """Return a client-safe name: the configfile, never an absolute path.

    A registered project, or one without a workflow URL, stores its directory in
    ``Run.workflow``, so an absolute value falls back to a neutral label.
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


def first_live_start(db: Session, project: Project) -> datetime | None:
    """Return when the first of the live runs started, None while all are queued."""
    return db.scalar(
        sa.select(sa.func.min(Run.started_at)).where(
            Run.project_id == project.id,
            Run.status.in_((RunStatus.QUEUED, RunStatus.RUNNING)),
        )
    )


def current_run_id(db: Session, project: Project) -> str | None:
    """Return the id of the oldest live run on the project, as a string, if any."""
    run = live_run(db, project)
    return None if run is None else str(run.id)


def require_workdir_writable(db: Session, project: Project) -> None:
    """Refuse a workdir write while a run is live on the project."""
    run = live_run(db, project)
    if run is not None:
        raise RunInProgressError(run)


def hold_off_runs(db: Session, project: Project) -> None:
    """Refuse a live run and keep a new one out until the transaction ends."""
    # A run is inserted under this row lock.
    db.scalar(sa.select(Project.id).where(Project.id == project.id).with_for_update())
    try:
        require_workdir_writable(db, project)
    except ConflictError:
        db.rollback()
        raise
