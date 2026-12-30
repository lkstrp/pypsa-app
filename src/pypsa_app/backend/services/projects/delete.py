"""Project deletion: flag live work, sample and release runs, delete row and files."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import (
    OPEN_STATUSES,
    AgentMessage,
    AgentSession,
    Project,
    ProjectRole,
    Run,
)
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.services.access.policy import Access, require
from pypsa_app.backend.services.runs import control
from pypsa_app.backend.workdir import history
from pypsa_app.backend.workdir.paths import (
    delete_project_files,
    is_checkout,
    project_dir,
)

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session


logger = logging.getLogger(__name__)


def _flag_live_jobs(db: Session, project: Project) -> None:
    """Ask the project's open turns to stop, no waiting."""
    turns = db.scalars(
        select(AgentMessage.id)
        .join(AgentSession, AgentMessage.session_id == AgentSession.id)
        .where(
            AgentSession.project_id == project.id,
            AgentMessage.status.in_(OPEN_STATUSES),
        )
    ).all()
    for turn_id in turns:
        if not queue.request_cancel(db, "turn", turn_id).held:
            queue.mark_done(db, "turn", turn_id)
    db.commit()


def _drop_folder_refs(project: Project) -> None:
    """Delete the app's refs from a folder that is still there, best-effort."""
    try:
        if is_checkout(project_dir(project), follow_gitfile=True):
            history.drop_refs(project)
    except Exception:
        logger.warning(
            "The project's refs were not deleted",
            extra={"project_id": str(project.id)},
            exc_info=True,
        )


def drop_project(db: Session, project: Project) -> None:
    """Delete the project row, which the database cascades to every child, then files.

    Rows go first: work in flight then finds no row and cannot re-create the files
    removed after.
    """
    root = project_dir(project)
    registered = project.path is not None
    db.delete(project)
    db.commit()
    if registered:
        _drop_folder_refs(project)
    delete_project_files(root, registered=registered)


def _run_ids(db: Session, project: Project) -> list[uuid.UUID]:
    return list(db.scalars(select(Run.id).where(Run.project_id == project.id)))


async def delete_project(db: Session, access: Access) -> MessageResponse:
    """Delete a project and everything attached to it, settling its active runs.

    Every run is settled and sampled before any is released, so a refused delete
    removes nothing. Only a run launched during the releases can refuse it later, when
    the runs released before have lost their jobs and logs but keep their rows.

    Raises:
        UnavailableError: A run's final usage could not be recorded.
    """
    require(access, ProjectRole.OWNER)
    project = access.project
    registered = project.path is not None
    await run_in_threadpool(_flag_live_jobs, db, project)
    # Each step commits, which expires the rows, so every run is loaded on its own.
    # Listed again after each step, a run may launch while others are handled.
    refusal = None
    sampled: set[uuid.UUID] = set()
    released: set[uuid.UUID] = set()
    while left := set(await run_in_threadpool(_run_ids, db, project)) - released:
        new = left - sampled
        for run_id in new:
            if run := await run_in_threadpool(db.get, Run, run_id):
                try:
                    await control.settle_and_sample(db, run)
                except UnavailableError as exc:
                    refusal = exc
        sampled |= new
        if new:
            continue
        if refusal:
            raise refusal
        run_id = left.pop()
        if run := await run_in_threadpool(db.get, Run, run_id):
            await control.release_run(db, run)
        released.add(run_id)
    await run_in_threadpool(drop_project, db, project)
    return MessageResponse(
        message="Project unregistered" if registered else "Project deleted"
    )
