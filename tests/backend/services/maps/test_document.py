"""The map save's acknowledgment of the revision it committed."""

from datetime import timedelta

import pytest
from sqlalchemy import update
from sqlalchemy.orm import Session

from pypsa_app.backend.models.base import utcnow
from pypsa_app.backend.models.maps import MapDocument
from pypsa_app.backend.services.maps import document as map_service
from tests.support.users import add_project, add_user, editor_access


def test_save_returns_its_own_revision_not_a_later_one(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    access = editor_access(add_project(db, add_user(db)))
    created = map_service.create_map(db, access, "M", None)
    document = map_service.load_map(db, created.id)
    assert document is not None
    other = utcnow() + timedelta(days=1)
    commit = db.commit

    def commit_then_another_editor_saves() -> None:
        commit()
        monkeypatch.setattr(db, "commit", commit)
        db.execute(
            update(MapDocument)
            .where(MapDocument.id == created.id)
            .values(name="theirs", updated_at=other)
        )
        commit()

    monkeypatch.setattr(db, "commit", commit_then_another_editor_saves)

    saved = map_service.save_map(
        db, access, document, expected=created.updated_at, name="mine", spec=None
    )

    assert saved.name == "mine"
    assert saved.updated_at != other
