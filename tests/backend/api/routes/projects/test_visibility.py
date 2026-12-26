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


def test_who_may_do_what_on_a_single_project(app: FastAPI, db: Session) -> None:
    owner_only = (OWNER_ROLE,)
    missing = ("Project not found",)
    signed_out = ("Authentication required",)
    one = "/projects/{id}"
    rename, show = {"json": {"name": "hijacked"}}, {"json": {"instance_visible": True}}
    both = {"json": {"name": "renamed", "instance_visible": True}}
    renamed = ('"name":"renamed"', '"instance_visible":true')
    described = {"json": {"description": "notes"}}
    editor_only = ("You need the editor role on this project.",)
    sharing_off = ("Instance-wide visibility is disabled on this instance",)
    hidden, visible, off = (False, True), (True, True), (True, False)
    # who, (instance visible, sharing on), request, answer
    table: list[tuple[Any, ...]] = [
        ("stranger", hidden, "GET", one, {}, 404, missing),
        ("stranger", hidden, "GET", one + "/contents", {}, 404, missing),
        ("stranger", visible, "GET", one, {}, 200, ('"name":"proj"',)),
        ("stranger", visible, "PATCH", one, rename, 403, owner_only),
        ("stranger", visible, "DELETE", one, {}, 403, owner_only),
        ("stranger", visible, "POST", one + "/workdir/files", UPLOAD, 403, editor_only),
        ("viewer", hidden, "PATCH", one, show, 403, owner_only),
        ("editor", hidden, "PATCH", one, rename, 403, owner_only),
        ("owner", hidden, "PATCH", one, both, 200, renamed),
        ("owner", hidden, "GET", "/projects/{unknown}", {}, 404, missing),
        ("anonymous", hidden, "GET", "/projects/", {}, 401, signed_out),
        ("anonymous", hidden, "GET", one, {}, 401, signed_out),
        ("stranger", off, "GET", one, {}, 404, missing),
        ("owner", (False, False), "PATCH", one, show, 422, sharing_off),
        ("owner", (False, False), "PATCH", one, described, 200, ('"notes"',)),
    ]
    for role, (shown, sharing), method, route, kwargs, status, body in table:
        owner = add_user(db)
        project = add_project(db, owner, instance_visible=shown)
        settings_override(
            mode="server", auth={"sharing_instance_visible_enabled": sharing}
        )
        if role == "owner":
            authenticate_as(app, owner)
        elif role == "anonymous":
            anonymous(app)
        else:
            user = add_user(db)
            if role != "stranger":
                add_member(db, project, user, ProjectRole[role.upper()])
            authenticate_as(app, user)

        res = TestClient(app).request(
            method, route.format(id=project.id, unknown=uuid.uuid4()), **kwargs
        )

        asked = (role, shown, sharing, method, route)
        assert res.status_code == status, asked
        for fragment in body:
            assert fragment in res.text, asked
        if status >= 400:
            db.refresh(project)
            assert (project.name, project.instance_visible) == ("proj", shown), asked


def test_the_list_names_what_the_caller_shares_and_their_role(
    app: FastAPI, db: Session
) -> None:
    """The admin bypass widens the role in a listed project, never the list."""
    stranger = add_user(db)
    add_project(db, stranger, name="theirs-private")
    add_project(db, stranger, instance_visible=True, name="theirs-public")
    client = TestClient(app)

    for caller, public in ((add_user(db), "viewer"), (admin_user(db), "owner")):
        add_project(db, caller, name="mine")
        add_member(db, add_project(db, stranger, name="joined"), caller)
        authenticate_as(app, caller)
        own = {"mine": "owner", "joined": "viewer"}
        for sharing, expected in (
            (True, {**own, "theirs-public": public}),
            (False, own),
        ):
            settings_override(
                mode="server", auth={"sharing_instance_visible_enabled": sharing}
            )

            res = client.get("/projects/")

            assert res.status_code == 200
            body = res.json()
            roles = {p["name"]: p["effective_role"] for p in body["data"]}
            assert roles == expected
            assert body["meta"]["total"] == len(expected)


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


def test_an_admin_reading_a_project_not_open_to_them_is_audited(
    app: FastAPI, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    """With sharing off, reading an open project is a genuine override."""
    owner, admin = add_user(db), admin_user(db)
    hidden = add_project(db, owner, name="hidden")
    shared = add_project(db, owner, instance_visible=True, name="open")
    authenticate_as(app, admin)

    for project, sharing, audited in (
        (hidden, True, True),
        (shared, True, False),
        (shared, False, True),
    ):
        settings_override(
            mode="server", auth={"sharing_instance_visible_enabled": sharing}
        )
        caplog.clear()
        with caplog.at_level(logging.INFO, logger=AUDIT_LOGGER):
            res = TestClient(app).get(f"/projects/{project.id}")

        assert res.status_code == 200
        lines = [
            (r.actor_id, r.project_id)
            for r in caplog.records
            if r.message == "admin.override"
        ]
        expected = [(str(admin.id), str(project.id))] if audited else []
        assert lines == expected, (project.name, sharing)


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
