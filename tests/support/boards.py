"""Board rows written straight to the database, to fill a board cheaply."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from pypsa_app.backend.models import BoardEntry
from pypsa_app.backend.models.boards import EntryOrigin

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def seed_added_rows(
    db: Session, project_id: uuid.UUID | str, scope_id: str, count: int
) -> None:
    """Add `count` rows to the results board of `scope_id`, as added figures.

    They point at no chart, so the board lists them as missing.
    """
    db.add_all(
        BoardEntry(
            project_id=uuid.UUID(str(project_id)),
            scope_kind="results",
            scope_id=scope_id,
            position=position,
            origin=EntryOrigin.ADDED,
        )
        for position in range(count)
    )
    db.commit()
