"""Helpers that put a project's files behind the door in a given state."""

from __future__ import annotations

import shutil
import uuid
from typing import TYPE_CHECKING

from pypsa_app.backend.models import Project, Run, RunStatus
from pypsa_app.backend.services.projects import publish as hub
from pypsa_app.backend.workdir.paths import project_dir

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


def publish_and_refill(db: Session, project: Project) -> None:
    """Publish the project and refill its tree, so large files are lazy links.

    Needs a `hub_bucket` and `store.lazy_min_bytes`.
    """
    hub.request_publish(db, project.id, cause="write")
    db.commit()
    assert hub.publish_project(project.id).version is not None
    shutil.rmtree(project_dir(project))
    hub.ensure_current(project.id)
