"""Helpers that put a project's files behind the door in a given state."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from pypsa_app.backend.models import Project, Run, RunStatus

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def add_pypsa_eur_run(db: Session, project: Project) -> Run:
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow="pypsa-eur",
        status=RunStatus.RUNNING,
    )
    db.add(run)
    db.commit()
    return run
