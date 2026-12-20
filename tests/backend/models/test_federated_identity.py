"""Unit tests for the FederatedIdentity model, uniqueness and cascade delete.

Calls the ORM directly through the `db` world session.
"""

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend.models import FederatedIdentity, User
from tests.support.users import add_user


def test_duplicate_issuer_subject_raises_integrity_error(db: Session) -> None:
    user_a = add_user(db, username="alice")
    user_b = add_user(db, username="bob")

    db.add(
        FederatedIdentity(
            user_id=user_a.id,
            issuer="https://idp.example.org",
            subject="sub-1",
        )
    )
    db.commit()

    db.add(
        FederatedIdentity(
            user_id=user_b.id,
            issuer="https://idp.example.org",
            subject="sub-1",
        )
    )
    with pytest.raises(IntegrityError):
        db.commit()


def test_same_subject_different_issuer_is_allowed(db: Session) -> None:
    user = add_user(db, username="carol")

    db.add(
        FederatedIdentity(
            user_id=user.id,
            issuer="https://idp-one.example.org",
            subject="sub-1",
        )
    )
    db.add(
        FederatedIdentity(
            user_id=user.id,
            issuer="https://idp-two.example.org",
            subject="sub-1",
        )
    )
    db.commit()  # no raise


def test_user_delete_cascades_the_identity_row(db: Session) -> None:
    """No relationship carries this, it exercises the schema's ON DELETE CASCADE."""
    user = add_user(db, username="dave")
    identity = FederatedIdentity(
        user_id=user.id,
        issuer="https://idp.example.org",
        subject="sub-2",
    )
    db.add(identity)
    db.commit()
    identity_id, user_id = identity.id, user.id

    db.delete(db.get(User, user_id))
    db.commit()

    assert db.get(FederatedIdentity, identity_id) is None
