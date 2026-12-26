"""HTTP-seam tests for the admin project list endpoint, GET only.

Read-only: an admin acts on a project through the ordinary project routes,
each audited by ``require_project``, so there is no delete route here to
test.
"""

import uuid

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.admin import router as admin_router
from pypsa_app.backend.models import (
    AgentSession,
    Project,
    Run,
    User,
)
from pypsa_app.backend.services.documents import service as documents
from tests.support.documents import add_report, compare_body
from tests.support.users import (
    add_member,
    add_project,
    add_user,
    editor_access,
)


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((admin_router, "/admin"),)


def add_run(db: Session, project: Project, workflow: str = "wf") -> Run:
    run = Run(id=uuid.uuid4(), project_id=project.id, workflow=workflow)
    db.add(run)
    db.commit()
    return run


def add_session(
    db: Session, project: Project, owner: User, name: str = "sess"
) -> AgentSession:
    session = AgentSession(user_id=owner.id, project_id=project.id, name=name)
    db.add(session)
    db.commit()
    return session


# --- GET /admin/projects ------------------------------------------------------


def test_the_list_counts_sorts_and_filters_every_project(
    app: FastAPI, db: Session
) -> None:
    """The admin is a member of neither project, and a chart is no report."""
    owner = add_user(db)
    busy = add_project(db, owner, name="Grid study", instance_visible=True)
    add_member(db, busy, add_user(db))
    add_run(db, busy)
    add_run(db, busy)
    for _ in range(3):
        add_report(db, busy)
    documents.create(db, editor_access(busy), "chart", "c", compare_body())
    add_session(db, busy, owner)
    add_project(db, owner, name="Alpha")
    client = TestClient(app)
    by_name = {"sort_by": "name", "sort_dir": "asc"}

    res = client.get("/admin/projects", params=by_name)

    assert res.status_code == 200
    assert res.json()["meta"]["total"] == 2
    fields = ("name", "instance_visible", "member_count", "run_count", "report_count")
    fields += ("session_count",)
    rows = res.json()["data"]
    assert [tuple(row[f] for f in fields) for row in rows] == [
        ("Alpha", False, 1, 0, 0, 0),
        ("Grid study", True, 2, 2, 3, 1),
    ]
    for row in rows:
        assert [o["username"] for o in row["owners"]] == [owner.username]

    grid = {"filter_q": '{"type": "text", "value": "Grid"}'}
    found = client.get("/admin/projects", params=grid).json()["data"]
    assert [p["name"] for p in found] == ["Grid study"]
