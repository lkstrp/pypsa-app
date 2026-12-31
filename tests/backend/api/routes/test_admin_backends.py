"""Admin backend management through HTTP.

test_admin_authorization.py pins what unauthorized callers get; this covers what
an admin can do: list and inspect backends, and manage a backend's allowlist.
"""

import logging
import uuid
from typing import Any

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.admin import router as admin_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import ComputeBackendRow, User
from pypsa_app.backend.services.access.audit import AUDIT_LOGGER
from pypsa_app.backend.services.accounts import users as users_service
from tests.support.settings import override_sign_up, settings_override
from tests.support.users import add_user


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((admin_router, "/admin"),)


def add_backend(db: Session, name: str = "local") -> ComputeBackendRow:
    b = ComputeBackendRow(name=name, type="slurm-ssh")
    db.add(b)
    db.commit()
    return b


def listed_ids(row: dict[str, Any]) -> list[str]:
    return [user["id"] for user in row["allowlist_users"]]


# --- routes ---------------------------------------------------------------


def test_admin_lists_backends_with_their_listed_users(
    app: FastAPI, db: Session
) -> None:
    backend = add_backend(db, "cluster")
    alice = add_user(db)
    [row] = TestClient(app).get("/admin/backends").json()
    assert (row["name"], row["allowlist_users"]) == ("cluster", [])

    res = TestClient(app).put(
        f"/admin/backends/{backend.id}/allowlist",
        json={"restricted": True, "user_ids": [str(alice.id)]},
    )
    assert res.status_code == 200

    listed = TestClient(app).get("/admin/backends")

    assert listed.status_code == 200
    [row] = listed.json()
    assert row["allowlist_users"] == [
        {"id": str(alice.id), "username": alice.username, "email": alice.email}
    ]


def test_unknown_backend_is_404(app: FastAPI, db: Session) -> None:
    res = TestClient(app).get(f"/admin/backends/{uuid.uuid4()}")

    assert res.status_code == 404


@pytest.mark.parametrize("open_signup", [True, False])
def test_access_is_reported_as_open_or_closed_to_members(
    app: FastAPI, db: Session, *, open_signup: bool
) -> None:
    override_sign_up(open_signup=open_signup)
    for name, kind, restricted in [
        ("cluster", "slurm-ssh", False),
        ("cluster-closed", "slurm-ssh", True),
        ("gone", "no-such-kind", False),
        ("local", "local", False),
        ("local-closed", "local", True),
    ]:
        db.add(ComputeBackendRow(name=name, type=kind, restricted=restricted))
    db.commit()

    rows = TestClient(app).get("/admin/backends").json()

    reported = {
        row["name"]: (row["restricted"], row["signup_closed"], row["open_to_members"])
        for row in rows
    }
    assert reported == {
        "cluster": (False, open_signup, not open_signup),
        "cluster-closed": (True, open_signup, False),
        "gone": (False, open_signup, not open_signup),
        "local": (False, False, True),
        "local-closed": (True, False, False),
    }


@pytest.mark.parametrize("budgets", [True, False])
def test_each_backend_says_whether_a_rate_is_entered(
    app: FastAPI, db: Session, *, budgets: bool
) -> None:
    """Null where the price is not looked up by name."""
    settings_override(
        mode="server",
        billing={"enabled": budgets, "backend_core_hour_rates": {"free": 0}},
    )
    add_backend(db, "cluster")
    add_backend(db, "free")
    db.add(ComputeBackendRow(name="gone", type="no-such-kind"))
    db.add(ComputeBackendRow(name="local", type="local"))
    db.commit()

    rows = TestClient(app).get("/admin/backends").json()

    assert {row["name"]: row["priced"] for row in rows} == {
        "cluster": False,
        "free": True,
        "gone": None,
        "local": None,
    }


def test_a_changed_rate_shows_in_the_next_read(app: FastAPI, db: Session) -> None:
    add_backend(db, "cluster")
    [before] = TestClient(app).get("/admin/backends").json()

    settings_override(billing={"backend_core_hour_rates": {"cluster": 2}})
    [after] = TestClient(app).get("/admin/backends").json()

    assert (before["priced"], after["priced"]) == (False, True)


# --- allowlist --------------------------------------------------------------


def test_put_allowlist_sets_users_and_audits_added(
    app: FastAPI, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    backend = add_backend(db)
    alice = add_user(db)
    bob = add_user(db)
    client = TestClient(app)

    with caplog.at_level(logging.INFO, logger=AUDIT_LOGGER):
        res = client.put(
            f"/admin/backends/{backend.id}/allowlist",
            json={"restricted": True, "user_ids": [str(alice.id), str(bob.id)]},
        )

        assert res.status_code == 200
        assert set(listed_ids(res.json())) == {str(alice.id), str(bob.id)}

        [record] = [
            r for r in caplog.records if r.message == "backend.allowlist_changed"
        ]
        assert record.actor_id
        assert record.backend_id == str(backend.id)
        assert set(record.added.split(",")) == {str(alice.id), str(bob.id)}
        assert record.removed == ""


def test_put_allowlist_dropping_one_id_logs_it_removed(
    app: FastAPI, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    backend = add_backend(db)
    alice = add_user(db)
    bob = add_user(db)
    client = TestClient(app)
    client.put(
        f"/admin/backends/{backend.id}/allowlist",
        json={"restricted": True, "user_ids": [str(alice.id), str(bob.id)]},
    )

    with caplog.at_level(logging.INFO, logger=AUDIT_LOGGER):
        caplog.clear()
        res = client.put(
            f"/admin/backends/{backend.id}/allowlist",
            json={"restricted": True, "user_ids": [str(alice.id)]},
        )

        assert res.status_code == 200
        assert listed_ids(res.json()) == [str(alice.id)]

        [record] = [
            r for r in caplog.records if r.message == "backend.allowlist_changed"
        ]
        assert record.added == ""
        assert record.removed == str(bob.id)
        caplog.clear()

        # Same set again: no change, nothing logged.
        same = client.put(
            f"/admin/backends/{backend.id}/allowlist",
            json={"restricted": True, "user_ids": [str(alice.id)]},
        )

        assert same.status_code == 200
        assert not [
            r for r in caplog.records if r.message == "backend.allowlist_changed"
        ]


def test_put_allowlist_empty_clears_it(app: FastAPI, db: Session) -> None:
    backend = add_backend(db)
    alice = add_user(db)
    client = TestClient(app)
    client.put(
        f"/admin/backends/{backend.id}/allowlist",
        json={"restricted": True, "user_ids": [str(alice.id)]},
    )

    res = client.put(
        f"/admin/backends/{backend.id}/allowlist",
        json={"restricted": True, "user_ids": []},
    )

    assert res.status_code == 200
    assert listed_ids(res.json()) == []


def test_put_allowlist_unknown_user_is_404_and_unchanged(
    app: FastAPI, db: Session
) -> None:
    backend = add_backend(db)
    alice = add_user(db)
    client = TestClient(app)
    client.put(
        f"/admin/backends/{backend.id}/allowlist",
        json={"restricted": True, "user_ids": [str(alice.id)]},
    )

    res = client.put(
        f"/admin/backends/{backend.id}/allowlist",
        json={"restricted": True, "user_ids": [str(alice.id), str(uuid.uuid4())]},
    )

    assert res.status_code == 404
    assert res.json()["detail"] == "User not found"

    unchanged = client.get(f"/admin/backends/{backend.id}")
    assert unchanged.status_code == 200
    assert unchanged.json()["name"] == "local"
    assert listed_ids(unchanged.json()) == [str(alice.id)]


@pytest.mark.parametrize(("count", "status"), [(10_000, 200), (10_001, 422)])
def test_an_allowlist_takes_at_most_10_000_ids(
    app: FastAPI, db: Session, count: int, status: int
) -> None:
    backend = add_backend(db)
    alice = add_user(db)

    # Repeats of one id, which the service folds, spare 10,000 user rows.
    res = TestClient(app).put(
        f"/admin/backends/{backend.id}/allowlist",
        json={"restricted": True, "user_ids": [str(alice.id)] * count},
    )

    assert res.status_code == status


def test_put_allowlist_sets_the_flag_beside_the_list(app: FastAPI, db: Session) -> None:
    backend = add_backend(db)
    zoe = add_user(db, username="zoe")
    adam = add_user(db, username="adam")
    client = TestClient(app)
    url = f"/admin/backends/{backend.id}"
    assert client.get(url).json()["restricted"] is True

    res = client.put(
        f"{url}/allowlist",
        json={"restricted": False, "user_ids": [str(zoe.id), str(adam.id)]},
    )

    assert res.status_code == 200
    stored = client.get(url).json()
    assert stored == res.json()
    assert stored["restricted"] is False
    assert [user["username"] for user in stored["allowlist_users"]] == ["adam", "zoe"]


def test_a_flag_only_change_is_audited(
    app: FastAPI, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    backend = add_backend(db)

    with caplog.at_level(logging.INFO, logger=AUDIT_LOGGER):
        res = TestClient(app).put(
            f"/admin/backends/{backend.id}/allowlist",
            json={"restricted": False, "user_ids": []},
        )

    assert res.status_code == 200
    [record] = [r for r in caplog.records if r.message == "backend.allowlist_changed"]
    assert (record.restricted, record.added, record.removed) == ("false", "", "")


def test_put_allowlist_without_the_flag_is_422(app: FastAPI, db: Session) -> None:
    backend = add_backend(db)

    res = TestClient(app).put(
        f"/admin/backends/{backend.id}/allowlist", json={"user_ids": []}
    )

    assert res.status_code == 422


def test_the_last_of_two_overlapping_saves_wins_as_a_whole(db: Session) -> None:
    if db.get_bind().dialect.name != "postgresql":
        pytest.skip("SQLite refuses the second writer instead of interleaving")
    alice, bob = add_user(db), add_user(db)
    backend = add_backend(db)
    backend.allowlist_users = [alice, bob]
    db.commit()
    backend_id, alice_id, bob_id = backend.id, alice.id, bob.id

    with new_session() as first, new_session() as second:
        rows = [s.get_one(ComputeBackendRow, backend_id) for s in (first, second)]
        assert [len(row.allowlist_users) for row in rows] == [2, 2]
        for session, row, user_id in zip(
            (first, second), rows, (alice_id, bob_id), strict=True
        ):
            users_service.set_backend_allowlist(
                session,
                row,
                restricted=True,
                user_ids=[user_id],
                actor=session.get_one(User, user_id),
            )

    db.expire_all()
    assert [user.id for user in backend.allowlist_users] == [bob_id]
