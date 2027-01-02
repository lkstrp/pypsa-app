"""A live run whose token the store accepts."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from pypsa_app.backend.models import Project, Run
from pypsa_app.backend.services.runs.tokens import mint_run_token
from tests.support.workdir import add_live_run

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def live_run(db: Session) -> tuple[Run, str]:
    """Commit a RUNNING run in a new project, and give it with its token."""
    project = Project(name=f"p-{uuid.uuid4().hex[:8]}", workflow_sha="sha1")
    db.add(project)
    db.commit()
    run = add_live_run(db, project)
    token = mint_run_token(db, run.id)
    db.commit()
    return run, token
