"""HTTP-seam tests for project-membership routes: list, add, change role,
remove, and search for a user to add.

The membership guard reuses ``require_project``, so the role ladder itself is
covered by test_project_routes.py; this file covers the membership-specific
refusals (last owner, unknown/duplicate user) and the audit trail each write
leaves.
"""

import contextlib
import logging
import threading
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Annotated

import pytest
from fastapi import APIRouter, FastAPI, Header
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import event
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.api.routes.project_members import router as members_router
from pypsa_app.backend.api.routes.projects import router as projects_router
from pypsa_app.backend.database import new_session, session_factory
from pypsa_app.backend.models import (
    ProjectMember,
    ProjectRole,
    User,
    UserStatus,
)
from pypsa_app.backend.services.access.audit import AUDIT_LOGGER
from tests.support.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    authenticate_as,
)


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return (
        (projects_router, "/projects"),
        (members_router, "/projects"),
    )


def test_viewer_lists_members_and_a_stranger_gets_404(
    app: FastAPI, db: Session
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    client = TestClient(app)

    authenticate_as(app, viewer)
    res = client.get(f"/projects/{project.id}/members")
    assert res.status_code == 200
    rows = res.json()["data"]
    assert {(r["user"]["username"], r["role"]) for r in rows} == {
        (owner.username, "owner"),
        (viewer.username, "viewer"),
    }

    authenticate_as(app, add_user(db))
    res = client.get(f"/projects/{project.id}/members")
    assert res.status_code == 404


def test_editor_post_is_403_owner_post_is_201_and_listed(
    app: FastAPI, db: Session
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    editor = add_user(db)
    add_member(db, project, editor, ProjectRole.EDITOR)
    newcomer = add_user(db)
    client = TestClient(app)

    authenticate_as(app, editor)
    res = client.post(
        f"/projects/{project.id}/members",
        json={"user_id": str(newcomer.id), "role": "viewer"},
    )
    assert res.status_code == 403

    authenticate_as(app, owner)
    res = client.post(
        f"/projects/{project.id}/members",
        json={"user_id": str(newcomer.id), "role": "editor"},
    )
    assert res.status_code == 201
    assert res.json()["user"]["username"] == newcomer.username
    assert res.json()["role"] == "editor"

    listed = client.get(f"/projects/{project.id}/members")
    assert newcomer.username in [r["user"]["username"] for r in listed.json()["data"]]

    second_owner = client.post(
        f"/projects/{project.id}/members",
        json={"user_id": str(add_user(db).id), "role": "owner"},
    )
    assert second_owner.status_code == 201
    assert second_owner.json()["role"] == "owner"


def test_admin_without_membership_posts_and_both_events_are_logged(
    app: FastAPI, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    project = add_project(db, add_user(db), name="secret")
    admin = admin_user(db)
    newcomer = add_user(db)
    authenticate_as(app, admin)

    with caplog.at_level(logging.INFO, logger=AUDIT_LOGGER):
        res = TestClient(app).post(
            f"/projects/{project.id}/members",
            json={"user_id": str(newcomer.id), "role": "viewer"},
        )

    assert res.status_code == 201, res.text
    events = {r.message: r for r in caplog.records}
    assert "admin.override" in events
    assert "member.added" in events
    added = events["member.added"]
    assert added.actor_id == str(admin.id)
    assert added.project_id == str(project.id)
    assert added.subject_id == str(newcomer.id)
    assert added.role == "viewer"


def test_adding_an_existing_member_is_409_unknown_user_is_404(
    app: FastAPI, db: Session
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    member = add_user(db)
    add_member(db, project, member, ProjectRole.VIEWER)
    authenticate_as(app, owner)
    client = TestClient(app)

    dup = client.post(
        f"/projects/{project.id}/members",
        json={"user_id": str(member.id), "role": "editor"},
    )
    assert dup.status_code == 409
    assert dup.json()["detail"] == "User is already a member"

    missing = client.post(
        f"/projects/{project.id}/members",
        json={"user_id": str(uuid.uuid4()), "role": "viewer"},
    )
    assert missing.status_code == 404
    assert missing.json()["detail"] == "User not found"


def test_a_project_keeps_an_owner_through_role_changes(
    app: FastAPI, db: Session
) -> None:
    owner, other, outsider = add_user(db), add_user(db), add_user(db)
    project = add_project(db, owner)
    add_member(db, project, other, ProjectRole.EDITOR)
    authenticate_as(app, owner)
    client = TestClient(app)

    for step, subject, role, status, fragment in (
        ("the only owner steps down", owner, "viewer", 409, "at least one owner"),
        ("no member", outsider, "viewer", 404, "Not a member"),
        ("a second owner", other, "owner", 200, "owner"),
        ("the first steps down", owner, "viewer", 200, "viewer"),
    ):
        res = client.patch(
            f"/projects/{project.id}/members/{subject.id}", json={"role": role}
        )

        assert res.status_code == status, step
        body = res.json()
        assert fragment in (body.get("detail") or body["role"]), step


def test_delete_only_owner_is_409_viewer_is_204_and_a_non_member_is_404(
    app: FastAPI, db: Session
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, owner)
    client = TestClient(app)

    res = client.delete(f"/projects/{project.id}/members/{owner.id}")
    assert res.status_code == 409
    assert res.json()["detail"] == "A project needs at least one owner"

    res = client.delete(f"/projects/{project.id}/members/{viewer.id}")
    assert res.status_code == 204

    res = client.delete(f"/projects/{project.id}/members/{viewer.id}")
    assert res.status_code == 404
    assert res.json()["detail"] == "Not a member"

    authenticate_as(app, viewer)
    res = client.get(f"/projects/{project.id}")
    assert res.status_code == 404


@pytest.mark.parametrize(
    ("method", "body", "success"),
    [("DELETE", None, 204), ("PATCH", {"role": "viewer"}, 200)],
    ids=["leave", "step_down"],
)
def test_two_owners_leaving_at_once_keep_one_owner(
    app: FastAPI,
    db: Session,
    method: str,
    body: dict[str, str] | None,
    success: int,
) -> None:
    if db.get_bind().dialect.name != "postgresql":
        pytest.skip("row locks need postgres")
    first = add_user(db)
    project = add_project(db, first)
    second = add_user(db)
    add_member(db, project, second, ProjectRole.OWNER)
    members_url = f"/projects/{project.id}/members"

    async def user_from_header(x_test_user: Annotated[uuid.UUID, Header()]) -> User:
        with new_session() as session:
            return session.get_one(User, x_test_user)

    app.dependency_overrides[get_current_user_optional] = user_from_header

    # Holds each write until both are past the owner check, and times out when a lock
    # keeps the other request from getting that far.
    both_writing = threading.Barrier(2, timeout=2)

    def wait_for_the_other_write(session: Session, *_: object) -> None:
        if any(isinstance(o, ProjectMember) for o in session.dirty | session.deleted):
            with contextlib.suppress(threading.BrokenBarrierError):
                both_writing.wait()

    event.listen(session_factory.current(), "before_flush", wait_for_the_other_write)

    def drop_own_ownership(user_id: uuid.UUID) -> Response:
        return TestClient(app).request(
            method,
            f"{members_url}/{user_id}",
            json=body,
            headers={"X-Test-User": str(user_id)},
        )

    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(drop_own_ownership, [first.id, second.id]))

    authenticate_as(app, admin_user(db))
    rows = TestClient(app).get(members_url).json()["data"]
    assert [r["role"] for r in rows].count("owner") == 1
    assert sorted(r.status_code for r in responses) == [success, 409]
    [refused] = [r for r in responses if r.status_code == 409]
    assert refused.json()["detail"] == "A project needs at least one owner"


def _lookup(app: FastAPI, db: Session) -> Callable[[str], Response]:
    """Sign an owner in and return the lookup call for a project of theirs."""
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)
    client = TestClient(app)
    url = f"/projects/{project.id}/members/lookup"
    return lambda q: client.get(url, params={"q": q})


@pytest.mark.parametrize(
    ("q", "email"),
    [
        ("Ada.Lovelace", None),
        ("  aDA.lOVELACE  ", None),
        ("Countess@Example.com", "Countess@Example.com"),
        ("  countess@EXAMPLE.com  ", "Countess@Example.com"),
    ],
)
def test_lookup_finds_by_full_name_or_address_and_shows_only_a_typed_address(
    app: FastAPI, db: Session, q: str, email: str | None
) -> None:
    target = add_user(
        db,
        username="Ada.Lovelace",
        email="Countess@Example.com",
        email_confirmed=True,
    )

    res = _lookup(app, db)(q)

    assert res.status_code == 200
    assert res.json() == {
        "user": {
            "id": str(target.id),
            "username": "Ada.Lovelace",
            "avatar_url": None,
            "email": email,
        }
    }


@pytest.mark.parametrize(
    "q",
    [
        "Ada",
        "Lovelace",
        "countess@exam",
        "@example.com",
        "nobody",
        "%",
        "Ada%",
        "Ada_Lovelace",
        "count_ss@example.com",
        "%@example.com",
        "   ",
    ],
)
def test_lookup_finds_nobody_by_a_part_or_a_wildcard(
    app: FastAPI, db: Session, q: str
) -> None:
    add_user(
        db,
        username="Ada.Lovelace",
        email="countess@example.com",
        email_confirmed=True,
    )

    res = _lookup(app, db)(q)

    assert res.status_code == 200
    assert res.json() == {"user": None}


def test_lookup_takes_an_underscore_as_itself(app: FastAPI, db: Session) -> None:
    add_user(db, username="axb")
    lookup = _lookup(app, db)
    assert lookup("a_b").json() == {"user": None}

    target = add_user(db, username="a_b")

    assert lookup("a_b").json()["user"]["id"] == str(target.id)


@pytest.mark.parametrize("status", [UserStatus.PENDING, UserStatus.DISABLED])
@pytest.mark.parametrize("q", ["sleeper", "sleeper@example.com"])
def test_lookup_hides_an_account_that_is_not_active(
    app: FastAPI, db: Session, status: UserStatus, q: str
) -> None:
    add_user(
        db,
        username="sleeper",
        email="sleeper@example.com",
        email_confirmed=True,
        status=status,
    )

    res = _lookup(app, db)(q)

    assert res.status_code == 200
    assert res.json() == {"user": None}


def test_lookup_finds_an_unconfirmed_account_by_name_only(
    app: FastAPI, db: Session
) -> None:
    target = add_user(db, username="claimant", email="hidden@example.com")
    lookup = _lookup(app, db)

    assert lookup("hidden@example.com").json() == {"user": None}
    assert lookup("claimant").json()["user"]["id"] == str(target.id)


def test_lookup_finds_a_name_older_than_the_rule(app: FastAPI, db: Session) -> None:
    target = add_user(db, username="Jörg/Old:1")

    res = _lookup(app, db)("Jörg/Old:1")

    assert res.json()["user"]["id"] == str(target.id)


def test_lookup_never_offers_a_name_that_looks_like_an_address(
    app: FastAPI, db: Session
) -> None:
    add_user(db, username="old@example.com")

    res = _lookup(app, db)("old@example.com")

    assert res.json() == {"user": None}


def test_lookup_refuses_a_text_longer_than_any_name(app: FastAPI, db: Session) -> None:
    assert _lookup(app, db)("a" * 256).status_code == 422


def test_lookup_route_is_403_for_a_non_owner(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    editor = add_user(db)
    add_member(db, project, editor, ProjectRole.EDITOR)
    authenticate_as(app, editor)

    res = TestClient(app).get(
        f"/projects/{project.id}/members/lookup", params={"q": "anything"}
    )
    assert res.status_code == 403


def test_each_write_logs_exactly_one_event_with_expected_fields(
    app: FastAPI, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    other = add_user(db)
    authenticate_as(app, owner)
    client = TestClient(app)

    with caplog.at_level(logging.INFO, logger=AUDIT_LOGGER):
        added = client.post(
            f"/projects/{project.id}/members",
            json={"user_id": str(other.id), "role": "viewer"},
        )
        assert added.status_code == 201

        [add_record] = [r for r in caplog.records if r.message == "member.added"]
        assert add_record.actor_id == str(owner.id)
        assert add_record.project_id == str(project.id)
        assert add_record.subject_id == str(other.id)
        assert add_record.role == "viewer"
        caplog.clear()

        changed = client.patch(
            f"/projects/{project.id}/members/{other.id}", json={"role": "editor"}
        )
        assert changed.status_code == 200

        [change_record] = [
            r for r in caplog.records if r.message == "member.role_changed"
        ]
        assert change_record.actor_id == str(owner.id)
        assert change_record.project_id == str(project.id)
        assert change_record.subject_id == str(other.id)
        assert change_record.role == "editor"
        assert change_record.old_role == "viewer"
        caplog.clear()

        removed = client.delete(f"/projects/{project.id}/members/{other.id}")
        assert removed.status_code == 204

        [remove_record] = [r for r in caplog.records if r.message == "member.removed"]
        assert remove_record.actor_id == str(owner.id)
        assert remove_record.project_id == str(project.id)
        assert remove_record.subject_id == str(other.id)
        assert remove_record.role == "editor"
