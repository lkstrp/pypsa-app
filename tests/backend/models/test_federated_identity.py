"""Unit tests for the FederatedIdentity model, uniqueness and cascade delete.

Calls the ORM directly through the `db` world session.
"""

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend.models import FederatedIdentity, User
from tests.support.users import add_user


def test_an_issuer_names_a_subject_once(db: Session) -> None:
    alice, bob = add_user(db, username="alice"), add_user(db, username="bob")

    def link(user: User, issuer: str) -> None:
        db.add(FederatedIdentity(user_id=user.id, issuer=issuer, subject="sub-1"))
        db.commit()

    link(alice, "https://idp-one.example.org")
    link(alice, "https://idp-two.example.org")
    with pytest.raises(IntegrityError):
        link(bob, "https://idp-one.example.org")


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
