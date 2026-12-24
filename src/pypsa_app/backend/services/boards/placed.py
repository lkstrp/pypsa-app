"""The check a chart document's save runs for the boards showing it."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.models import BoardEntry
from pypsa_app.backend.schemas.boards import PlaceDefinition
from pypsa_app.backend.schemas.documents import ChartBody
from pypsa_app.backend.services.boards.kinds import KINDS

if TYPE_CHECKING:
    import uuid

    from pydantic import BaseModel
    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.access.policy import Access

__all__ = ["check_placed"]


@dataclass
class _Placed:
    """The board a row sits on, as a kind's check reads it."""

    db: Session
    scope_id: str


def check_placed(
    db: Session, access: Access, document_id: uuid.UUID, body: BaseModel
) -> None:
    """Refuse a chart body that a board showing the document would not take."""
    if not isinstance(body, ChartBody):
        return
    item = PlaceDefinition(definition=body.definition, caption=body.caption)
    rows = db.scalars(select(BoardEntry).where(BoardEntry.document_id == document_id))
    for row in rows.all():
        KINDS[row.scope_kind.value].check_item(
            _Placed(db, row.scope_id), access, "The chart", item
        )
