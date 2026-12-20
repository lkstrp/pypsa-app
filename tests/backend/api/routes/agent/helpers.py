"""Helpers shared by the agent route tests."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.models import (
    Project,
    ProjectMember,
    ProjectRole,
    User,
)
from pypsa_app.backend.settings import API_V1_PREFIX

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"


def _create_session(agent_client, project_id: str) -> str:
    r = agent_client.post(
        f"{AGENT_PREFIX}/sessions/", json={"name": "chat", "project_id": project_id}
    )
    assert r.status_code == 201
    return r.json()["id"]


def _session_row(agent_client, session_id: str) -> dict:
    return agent_client.get(f"{AGENT_PREFIX}/sessions/{session_id}").json()


def _caller(db: Session) -> User:
    """The admin the app fixture authenticates as."""
    return db.scalar(select(User).where(User.username == "system"))


def _add_project(db: Session, owner: User) -> Project:
    project = Project(name="p")
    project.members.append(ProjectMember(user_id=owner.id, role=ProjectRole.OWNER))
    db.add(project)
    db.commit()
    db.refresh(project)
    return project
