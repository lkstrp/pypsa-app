"""Where boards show a chart."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from sqlalchemy import select

from pypsa_app.backend.models import BoardEntry
from pypsa_app.backend.schemas.documents import DocumentUse
from pypsa_app.backend.services.boards.address import address_of
from pypsa_app.backend.services.boards.kinds import board_name

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.address import Address
    from pypsa_app.backend.schemas.boards import ScopeKind

__all__ = ["board_use", "board_uses"]


def board_use(db: Session, project: Project, place: Address) -> DocumentUse:
    """Return the use by the figure at `place`, an address as `place_of` spells it."""
    kind = cast("ScopeKind", place.section)
    return DocumentUse(
        holder="board",
        address=str(place),
        title=board_name(db, project, kind, place.id),
        pinned=False,
        session_id=None,
    )


def board_uses(
    db: Session, project: Project, document_id: uuid.UUID
) -> list[DocumentUse]:
    """Return the figures showing the document."""
    rows = db.scalars(
        select(BoardEntry)
        .where(
            BoardEntry.project_id == project.id, BoardEntry.document_id == document_id
        )
        .order_by(BoardEntry.created_at, BoardEntry.id)
    )
    return [
        board_use(
            db,
            project,
            address_of(
                cast("ScopeKind", row.scope_kind), row.scope_id, row.slug or str(row.id)
            ),
        )
        for row in rows
    ]
