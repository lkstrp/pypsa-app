"""Run routes: the role matrix, viewer through anonymous and pending."""

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.models import (
    ProjectRole,
    RunStatus,
    UserStatus,
)
from pypsa_app.backend.services.runs import console
from tests.backend.api.routes.runs.helpers import add_run
from tests.support.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    anonymous,
    authenticate_as,
)

_NEEDS_EDITOR = "You need the editor role on this project."
_NOT_FOUND = "Run not found"
_ANONYMOUS = "Authentication required"

# (role, method, path, status, body fragment), `{unknown}` is a run id nobody created.
ACCESS = [
    ("viewer", "GET", "/runs/{run}", 200, '"effective_role":"viewer"'),
    ("viewer", "GET", "/runs/{run}/jobs", 200, '"jobs"'),
    ("viewer", "GET", "/runs/{run}/config", 200, "run:"),
    ("viewer", "GET", "/runs/{run}/logs?format=text", 200, "line one"),
    ("viewer", "POST", "/runs/{run}/cancel", 403, _NEEDS_EDITOR),
    ("viewer", "DELETE", "/runs/{run}", 403, _NEEDS_EDITOR),
    ("editor", "POST", "/runs/{run}/cancel", 200, "Run cancelled"),
    ("editor", "DELETE", "/runs/{run}", 200, "Run removed"),
    ("stranger", "GET", "/runs/{run}", 404, _NOT_FOUND),
    ("stranger", "POST", "/runs/{run}/cancel", 404, _NOT_FOUND),
    ("stranger", "DELETE", "/runs/{run}", 404, _NOT_FOUND),
    ("stranger", "GET", "/runs/{run}/jobs", 404, _NOT_FOUND),
    ("visible_stranger", "GET", "/runs/{run}", 200, '"effective_role":"viewer"'),
    ("admin", "GET", "/runs/{unknown}", 404, _NOT_FOUND),
    ("admin", "POST", "/runs/{unknown}/cancel", 404, _NOT_FOUND),
    ("admin", "DELETE", "/runs/{unknown}", 404, _NOT_FOUND),
    ("admin", "GET", "/runs/{unknown}/logs", 404, _NOT_FOUND),
    ("admin", "GET", "/runs/{unknown}/logs?format=text", 404, _NOT_FOUND),
    ("admin", "GET", "/runs/{unknown}/logs?format=json", 404, _NOT_FOUND),
    ("admin", "PATCH", "/runs/{run}", 405, "Method Not Allowed"),
    ("anonymous", "GET", "/runs/", 401, _ANONYMOUS),
    ("anonymous", "GET", "/runs/{run}", 401, _ANONYMOUS),
    ("anonymous", "GET", "/runs/{run}/logs", 401, _ANONYMOUS),
    ("anonymous", "GET", "/runs/{run}/logs?format=text", 401, _ANONYMOUS),
    ("anonymous", "GET", "/runs/{run}/logs?format=json", 401, _ANONYMOUS),
    ("pending", "GET", "/runs/", 403, "account_pending"),
]

_MEMBER_ROLES = {"viewer": ProjectRole.VIEWER, "editor": ProjectRole.EDITOR}


@pytest.mark.parametrize(
    ("role", "method", "path", "status", "fragment"),
    ACCESS,
    ids=[f"{r}-{m}-{p}" for r, m, p, _s, _f in ACCESS],
)
def test_run_routes_by_role(
    app: FastAPI,
    db: Session,
    role: str,
    method: str,
    path: str,
    status: int,
    fragment: str,
) -> None:
    owner = admin_user(db) if role == "admin" else add_user(db)
    project = add_project(db, owner, instance_visible=role == "visible_stranger")
    # Cancel needs a live run, a text log read on one would follow it.
    status_of_run = RunStatus.RUNNING if method == "POST" else RunStatus.COMPLETED
    run = add_run(db, project, status=status_of_run)
    run.config_snapshot = "run:\n  name: test\n"
    db.commit()
    console.append(run.id, "line one\n")
    if role in _MEMBER_ROLES:
        member = add_user(db)
        add_member(db, project, member, _MEMBER_ROLES[role])
        authenticate_as(app, member)
    elif role in {"stranger", "visible_stranger"}:
        authenticate_as(app, add_user(db))
    elif role == "pending":
        authenticate_as(app, add_user(db, status=UserStatus.PENDING))
    elif role == "anonymous":
        anonymous(app)

    res = TestClient(app).request(method, path.format(run=run.id, unknown=uuid.uuid4()))

    assert res.status_code == status
    assert fragment in res.text
