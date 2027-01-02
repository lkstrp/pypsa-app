"""The `reconcile` job entry: one project's network lifecycle pass."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from pypsa_app.backend.database import new_session
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.jobs.queue import TASK_ATTEMPTS_CAP
from pypsa_app.backend.models import Project
from pypsa_app.backend.services.networks.reconcile import (
    CONVERSION_RETRY_DELAYS,
    reconcile,
)
from pypsa_app.backend.services.networks.scan import enqueue_reconcile, scan
from pypsa_app.backend.services.runs.live import live_run

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence

    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


def entry(
    project_id: uuid.UUID,
    *,
    retry_delays: Sequence[float] = CONVERSION_RETRY_DELAYS,
) -> int:
    """Reconcile the project's networks and close the job, 0 meaning it is settled."""
    with new_session() as db:
        project = db.get(Project, project_id)
        if project is None:
            queue.mark_done(db, "reconcile", project_id)
            db.commit()
            return 0
        job = queue.open_job(db, "reconcile", project_id)
        attempts = 0 if job is None else job.attempts
        if attempts > TASK_ATTEMPTS_CAP:
            logger.warning(
                "Reconcile gave up after %d attempts",
                attempts,
                extra={"project_id": str(project_id)},
            )
            queue.mark_done(db, "reconcile", project_id)
            db.commit()
            return 0
        db.expunge(project)
    seen = reconcile(project, retry_delays=retry_delays)
    with new_session() as db:
        queue.mark_done(db, "reconcile", project_id)
        db.commit()
        if seen is not None:
            _enqueue_unseen(db, project, seen)
    return 0


def _enqueue_unseen(db: Session, project: Project, seen: frozenset[str]) -> None:
    """Open a new job for work that landed after the pass listed, not for seen work."""
    try:
        live = live_run(db, project) is not None
        later = scan(db, project, live=live).work_keys()
        if later - seen:
            enqueue_reconcile(db, project.id)
    except Exception:
        logger.exception(
            "Reconcile follow-up scan failed", extra={"project_id": str(project.id)}
        )
