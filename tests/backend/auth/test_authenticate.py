"""The auth-disabled system user, looked up like any other username."""

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pypsa_app.backend.auth.authenticate import ensure_system_user
from pypsa_app.backend.models import LedgerEntry, User


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    """Local mode, the only one with a system user, has no postgres leg."""
    return {"mode": "local"}


def test_ensure_system_user_reuses_a_case_variant_row(db: Session) -> None:
    """A stored `System` is the system user, not a collision on the lower index."""
    seeded = db.scalar(select(User).where(User.username == "system"))
    seeded.username = "System"
    db.commit()

    assert ensure_system_user(db).id == seeded.id
    assert (
        db.scalar(select(func.count()).where(func.lower(User.username) == "system"))
        == 1
    )


def test_a_new_system_user_gets_no_credit(db: Session) -> None:
    db.delete(db.scalar(select(User).where(User.username == "system")))
    db.commit()

    ensure_system_user(db)

    assert db.scalars(select(LedgerEntry)).all() == []
