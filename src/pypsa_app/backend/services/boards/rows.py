"""Board row operations that need nothing beyond the table."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import delete, update

from pypsa_app.backend.models import BoardEntry

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.boards import ScopeKind

__all__ = ["drop_board", "release_document"]


def drop_board(
    db: Session, project_id: uuid.UUID, kind: ScopeKind, scope_id: str
) -> None:
    """Delete every stored row of one board, leaving the commit to the caller."""
    db.execute(
        delete(BoardEntry).where(
            BoardEntry.project_id == project_id,
            BoardEntry.scope_kind == kind,
            BoardEntry.scope_id == scope_id,
        )
    )


def release_document(db: Session, document_id: uuid.UUID) -> None:
    """Detach a document about to be deleted from the slots flipped under it.

    Every other row pointing to it goes with it. The commit is the caller's.
    """
    db.execute(
        update(BoardEntry)
        .where(BoardEntry.document_id == document_id, BoardEntry.flipped.is_(True))
        .values(document_id=None)
    )
