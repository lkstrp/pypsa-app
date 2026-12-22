"""Project routes: listing, visibility, roles and audit."""

import logging
import uuid
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.models import (
    ProjectRole,
)
from pypsa_app.backend.services.access.audit import AUDIT_LOGGER
from tests.support.settings import settings_override
from tests.support.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    anonymous,
    authenticate_as,
)


def test_list_paginates(app: FastAPI, db: Session) -> None:
    owner = admin_user(db)
    for i in range(3):
        add_project(db, owner, name=f"p{i}")

    res = TestClient(app).get("/projects/", params={"limit": 2, "offset": 1})

    assert res.status_code == 200
    body = res.json()
    assert body["meta"] == {"total": 3, "offset": 1, "limit": 2, "count": 2}


def test_invalid_filter_q_is_422(app: FastAPI) -> None:
    res = TestClient(app).get("/projects/", params={"filter_q": "not json"})

    assert res.status_code == 422


UPLOAD = {
    "data": {"path": "a.txt"},
    "files": {"file": ("a.txt", b"x", "text/plain")},
}
OWNER_ROLE = "You need the owner role on this project."
SHARING_OFF = {"sharing_instance_visible_enabled": False}


@pytest.mark.parametrize(
    ("role", "visible", "sharing_off", "method", "route", "kwargs", "status", "body"),
    [
        (
            "stranger",
            False,
            False,
            "GET",
            "/projects/{id}",
            {},
            404,
            ("Project not found",),
        ),
        (
            "stranger",
            False,
            False,
            "GET",
            "/projects/{id}/contents",
            {},
            404,
            ("Project not found",),
        ),
        ("stranger", True, False, "GET", "/projects/{id}", {}, 200, ('"name":"proj"',)),
        (
            "stranger",
            True,
            False,
            "PATCH",
            "/projects/{id}",
            {"json": {"name": "hijacked"}},
            403,
            (OWNER_ROLE,),
        ),
        ("stranger", True, False, "DELETE", "/projects/{id}", {}, 403, (OWNER_ROLE,)),
        (
            "stranger",
            True,
            False,
            "POST",
            "/projects/{id}/workdir/files",
            UPLOAD,
            403,
            ("You need the editor role on this project.",),
        ),
        (
            "viewer",
            False,
            False,
            "PATCH",
            "/projects/{id}",
            {"json": {"instance_visible": True}},
            403,
            (OWNER_ROLE,),
        ),
        (
            "editor",
            False,
            False,
            "PATCH",
            "/projects/{id}",
            {"json": {"name": "hijacked"}},
            403,
            (OWNER_ROLE,),
        ),
        (
            "owner",
            False,
            False,
            "PATCH",
            "/projects/{id}",
            {"json": {"name": "renamed", "instance_visible": True}},
            200,
            ('"name":"renamed"', '"instance_visible":true'),
        ),
        (
            "owner",
            False,
            False,
            "GET",
            "/projects/{unknown}",
            {},
            404,
            ("Project not found",),
        ),
        (
            "anonymous",
            False,
            False,
            "GET",
            "/projects/",
            {},
            401,
            ("Authentication required",),
        ),
        (
            "anonymous",
            False,
            False,
            "GET",
            "/projects/{id}",
            {},
            401,
            ("Authentication required",),
        ),
        (
            "stranger",
            True,
            True,
            "GET",
            "/projects/{id}",
            {},
            404,
            ("Project not found",),
        ),
        (
            "owner",
            False,
            True,
            "PATCH",
            "/projects/{id}",
            {"json": {"instance_visible": True}},
            422,
            ("Instance-wide visibility is disabled on this instance",),
        ),
        (
            "owner",
            False,
            True,
            "PATCH",
            "/projects/{id}",
            {"json": {"description": "notes"}},
            200,
            ('"description":"notes"',),
        ),
    ],
)
def test_access_to_a_single_project_by_role(
    app: FastAPI,
    db: Session,
    role: str,
    *,
    visible: bool,
    sharing_off: bool,
    method: str,
    route: str,
    kwargs: dict[str, Any],
    status: int,
    body: tuple[str, ...],
) -> None:
    owner = add_user(db)
    project = add_project(db, owner, instance_visible=visible)
    if role == "owner":
        authenticate_as(app, owner)
    elif role == "anonymous":
        anonymous(app)
    else:
        user = add_user(db)
        if role != "stranger":
            add_member(db, project, user, ProjectRole[role.upper()])
        authenticate_as(app, user)
    if sharing_off:
        settings_override(mode="server", auth=SHARING_OFF)

    res = TestClient(app).request(
        method, route.format(id=project.id, unknown=uuid.uuid4()), **kwargs
    )

    assert res.status_code == status
    for fragment in body:
        assert fragment in res.text
    if status >= 400:
        db.refresh(project)
        assert project.name == "proj"
        assert project.instance_visible is visible


@pytest.mark.parametrize(
    ("role", "sharing_off", "expected"),
    [
        ("user", False, {"theirs-public", "mine"}),
        ("user", True, {"mine"}),
        # The admin bypass widens lookup by id, never the list query.
        ("admin", False, {"theirs-public", "mine"}),
    ],
)
def test_the_list_shows_own_and_instance_visible_projects_only(
    app: FastAPI, db: Session, role: str, expected: set[str], *, sharing_off: bool
) -> None:
    stranger = add_user(db)
    add_project(db, stranger, name="theirs-private")
    add_project(db, stranger, instance_visible=True, name="theirs-public")
    caller = admin_user(db) if role == "admin" else add_user(db)
    add_project(db, caller, name="mine")
    authenticate_as(app, caller)
    if sharing_off:
        settings_override(mode="server", auth=SHARING_OFF)

    res = TestClient(app).get("/projects/")

    assert res.status_code == 200
    assert {p["name"] for p in res.json()["data"]} == expected


def test_patch_flipping_instance_visible_logs_the_event_resend_logs_nothing(
    app: FastAPI, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)
    client = TestClient(app)

    with caplog.at_level(logging.INFO, logger=AUDIT_LOGGER):
        flipped = client.patch(
            f"/projects/{project.id}", json={"instance_visible": True}
        )
        assert flipped.status_code == 200
        [record] = [
            r for r in caplog.records if r.message == "project.visibility_changed"
        ]
        assert record.actor_id == str(owner.id)
        assert record.project_id == str(project.id)
        assert record.instance_visible == "True"
        caplog.clear()

        resent = client.patch(
            f"/projects/{project.id}", json={"instance_visible": True}
        )
        assert resent.status_code == 200
        assert not [
            r for r in caplog.records if r.message == "project.visibility_changed"
        ]


@pytest.mark.parametrize(
    ("visible", "sharing_off", "audited"),
    [(False, False, True), (True, False, False), (True, True, True)],
    ids=["hidden", "instance-visible", "instance-visible-with-sharing-off"],
)
def test_an_admin_reading_a_project_they_do_not_belong_to_is_audited_as_an_override(
    app: FastAPI,
    db: Session,
    caplog: pytest.LogCaptureFixture,
    *,
    visible: bool,
    sharing_off: bool,
    audited: bool,
) -> None:
    """With sharing off, reading an open project is a genuine override."""
    project = add_project(db, add_user(db), instance_visible=visible, name="secret")
    admin = admin_user(db)
    authenticate_as(app, admin)
    if sharing_off:
        settings_override(mode="server", auth=SHARING_OFF)

    with caplog.at_level(logging.INFO, logger=AUDIT_LOGGER):
        res = TestClient(app).get(f"/projects/{project.id}")

    assert res.status_code == 200
    records = [r for r in caplog.records if r.message == "admin.override"]
    if audited:
        [record] = records
        assert record.actor_id == str(admin.id)
        assert record.project_id == str(project.id)
    else:
        assert not records


def test_response_reports_instance_visible_false_when_disabled_even_if_the_row_is_true(
    app: FastAPI, db: Session
) -> None:
    owner = admin_user(db)
    project = add_project(db, owner, instance_visible=True)
    settings_override(mode="server", auth=SHARING_OFF)

    res = TestClient(app).get(f"/projects/{project.id}")

    assert res.status_code == 200
    assert res.json()["instance_visible"] is False
    db.refresh(project)
    assert project.instance_visible is True
