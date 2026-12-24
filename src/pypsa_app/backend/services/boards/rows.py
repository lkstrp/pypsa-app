"""Board row operations that need no board's catalogue."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import delete, select, update

from pypsa_app.backend.models import BoardEntry

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.boards import ScopeKind

__all__ = ["drop_board", "is_placed", "release_document"]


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
    """Ready the rows pointing to a document about to be deleted.

    A flipped slot is detached and any other slot row goes, so the slot shows its
    recipe. An appended row stays, and the foreign key takes its document. The
    commit is the caller's.
    """
    db.execute(
        update(BoardEntry)
        .where(BoardEntry.document_id == document_id, BoardEntry.flipped.is_(True))
        .values(document_id=None)
    )
    db.execute(
        delete(BoardEntry).where(
            BoardEntry.document_id == document_id, BoardEntry.slug.is_not(None)
        )
    )


def is_placed(db: Session, document_id: uuid.UUID) -> bool:
    """Return whether a board row points to the document."""
    query = select(BoardEntry.id).where(BoardEntry.document_id == document_id)
    return db.scalar(query.limit(1)) is not None
