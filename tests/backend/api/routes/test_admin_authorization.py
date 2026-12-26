"""Admin routes reject before they look anything up.

Two defects motivate this. Handlers in admin/backends.py declared no admin
gate at all and were protected only by a check buried in get_backend. And in
admin/users.py the resource lookup resolved first, so an unauthenticated caller
got 404 for an id that does not exist and 401 for one that does — a way to test
whether a user id is real without being allowed to read it.
"""

import re
import uuid

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.admin import router as admin_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    ComputeBackendRow,
    User,
    UserRole,
    UserStatus,
)
from tests.support.users import anonymous, authenticate_as


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((admin_router, "/admin"),)


@pytest.fixture
def real_user_id(app: FastAPI) -> uuid.UUID:
    with new_session() as db:
        user = User(username="target", role=UserRole.MEMBER, status=UserStatus.ACTIVE)
        db.add(user)
        db.commit()
        return user.id


def as_plain_user(app: FastAPI) -> None:
    with new_session() as db:
        user = User(
            username=f"plain-{uuid.uuid4().hex[:6]}",
            role=UserRole.MEMBER,
            status=UserStatus.ACTIVE,
        )
        db.add(user)
        db.commit()
        db.refresh(user)

    authenticate_as(app, user)


def test_an_admin_gets_404_for_an_invented_user_or_backend_id(app: FastAPI) -> None:
    with new_session() as db:
        admin = User(
            username="the-admin", role=UserRole.ADMIN, status=UserStatus.ACTIVE
        )
        db.add(admin)
        db.commit()
        db.refresh(admin)
    authenticate_as(app, admin)
    client = TestClient(app)

    assert client.get(f"/admin/users/{uuid.uuid4()}").status_code == 404
    assert client.get(f"/admin/backends/{uuid.uuid4()}").status_code == 404


@pytest.mark.parametrize(
    ("signed_in", "status"), [(False, 401), (True, 403)], ids=["anonymous", "member"]
)
def test_every_admin_route_refuses_before_it_looks_anything_up(
    app: FastAPI, real_user_id: uuid.UUID, *, signed_in: bool, status: int
) -> None:
    """A real id and an invented one answer alike, so neither can be probed for."""
    with new_session() as db:
        backend = ComputeBackendRow(name="probe", type="local")
        db.add(backend)
        db.commit()
        real = {"user_id": real_user_id, "backend_id": backend.id}
    if signed_in:
        as_plain_user(app)
    else:
        anonymous(app)
    client = TestClient(app)
    routes = [
        (method.upper(), path)
        for path, methods in app.openapi()["paths"].items()
        for method in methods
    ]
    assert len(routes) > 20

    leaks = {}
    for method, path in routes:
        names = re.findall(r"{(\w+)}", path)
        for ids in (real, {}):
            url = path.format_map({n: ids.get(n, uuid.uuid4()) for n in names})
            code = client.request(method, url).status_code
            if code != status:
                leaks[method, path, bool(ids)] = code

    assert leaks == {}
