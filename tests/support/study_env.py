"""Shared fixtures of the study family tests: a session with an open study."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.models import AgentSession, Project, Study, User
from pypsa_app.backend.services.assistant.turn_types import ProjectDirInfo
from tests.support.agent import deps_for
from tests.support.knowledge import FIXTURE_TREE
from tests.support.settings import EXEC_HOST_SETTINGS
from tests.support.study import local_git_repo, registered_project, study_for

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.agent.deps import TurnDeps


def study_settings() -> dict[str, object]:
    """Applied on both database legs, so `db`-only tests run in this mode too."""
    return {
        "mode": "server",
        "app": {"knowledge_dir": str(FIXTURE_TREE), "default_model": "alpha"},
        **EXEC_HOST_SETTINGS,
    }


def study_env(
    db: Session, tmp_path: Path
) -> tuple[Session, User, Project, AgentSession, Study, TurnDeps]:
    """A session with its open study row."""
    user = db.scalar(select(User).where(User.username == "system"))
    project = registered_project(db, user, local_git_repo(tmp_path))
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    study = study_for(db, session)
    deps = deps_for(
        db,
        user=user,
        project_row=project,
        session=session,
        project=ProjectDirInfo(
            project_id=str(project.id), workflow_url=None, workdir=project.path
        ),
    )
    return db, user, project, session, study, deps
