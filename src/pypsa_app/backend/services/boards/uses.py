"""Where board rows use a chart document."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.models import BoardEntry
from pypsa_app.backend.schemas.documents import DocumentUse
from pypsa_app.backend.services.boards.address import address_of

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project

__all__ = ["board_uses"]


def board_uses(db: Session, project: Project, address: str) -> list[DocumentUse]:
    """Return the figures showing the document, as addresses `resolve_address` takes."""
    kind, _, ident = address.partition(":")
    if kind != "chart":
        return []
    document_id = uuid.UUID(ident)
    rows = db.scalars(
        select(BoardEntry)
        .where(
            BoardEntry.project_id == project.id, BoardEntry.document_id == document_id
        )
        .order_by(BoardEntry.created_at, BoardEntry.id)
    )
    return [
        DocumentUse(
            holder="board",
            address=str(
                address_of(row.scope_kind.value, row.scope_id, str(row.slug or row.id))
            ),
        )
        for row in rows
    ]
