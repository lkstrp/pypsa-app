"""A study's row lifecycle: opened on first write, closed on a result run."""

import logging
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.models import AgentSession, Project, Study, StudyRun, utcnow
from pypsa_app.backend.workdir import git
from pypsa_app.backend.workdir.paths import has_workflow

logger = logging.getLogger(__name__)


def open_study_of(db: Session, session_id: UUID) -> Study | None:
    """Return the session's study with no `closed_at`, `None` when there is none."""
    return db.scalars(
        select(Study)
        .where(Study.session_id == session_id, Study.closed_at.is_(None))
        .order_by(Study.created_at.desc())
    ).first()


def open_study(db: Session, session: AgentSession) -> Study:
    """Return the session's open study, inserted and flushed when it has none."""
    study = open_study_of(db, session.id)
    if study is None:
        study = Study(
            project_id=session.project_id,
            session_id=session.id,
            workflow_base=_registered_head(db.get_one(Project, session.project_id)),
        )
        db.add(study)
        db.flush()
    return study


def _registered_head(project: Project) -> str | None:
    """Return the `HEAD` of a registered folder with a workflow, else None."""
    if project.path is None:
        return None
    if not has_workflow(project):
        return None
    head = git.resolve_ref(project, "HEAD")
    if head is None:
        logger.warning(
            "No HEAD to record as the workflow base",
            extra={"project_id": str(project.id)},
        )
    return head


def prior_run_ids(db: Session, study_id: UUID) -> list[UUID]:
    """Return the run ids of the study's submissions, oldest first."""
    return list(
        db.scalars(
            select(StudyRun.run_id)
            .where(StudyRun.study_id == study_id)
            .order_by(StudyRun.submitted_at, StudyRun.run_id)
        )
    )


def mark_closed(db: Session, study: Study, run_id: UUID) -> None:
    """Stamp the study closed on `run_id`. Caller checks the run may close it."""
    study.closed_at = utcnow()
    study.result_run_id = run_id
    db.flush()


__all__ = [
    "mark_closed",
    "open_study",
    "open_study_of",
    "prior_run_ids",
]
