"""Undo of the row changes placing made."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.models import BoardEntry, Document
from pypsa_app.backend.services.documents import store

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.boards import RowChange

__all__ = ["take_back"]


def _free(db: Session, row: BoardEntry, document_id: uuid.UUID) -> bool:
    """Return whether the document exists and no other row of the board shows it."""
    if db.scalar(select(Document.id).where(Document.id == document_id)) is None:
        return False
    query = select(BoardEntry.id).where(
        BoardEntry.project_id == row.project_id,
        BoardEntry.scope_kind == row.scope_kind,
        BoardEntry.scope_id == row.scope_id,
        BoardEntry.document_id == document_id,
    )
    return db.scalar(query.limit(1)) is None


def take_back(db: Session, project_id: uuid.UUID, change: RowChange) -> None:
    """Undo one row change, unless the row no longer points where it left it.

    A made row goes. A repointed one points to `before` again, which is listed, and
    without it an adjusted slot shows its recipe and an appended row is left missing.
    The caller holds the lock on `before` and commits.
    """
    row = db.scalars(
        select(BoardEntry)
        .where(
            BoardEntry.id == change.entry_id,
            BoardEntry.project_id == project_id,
            BoardEntry.document_id == change.after,
        )
        .execution_options(populate_existing=True)
    ).first()
    if row is None:
        return
    before = change.before
    if before is not None and not _free(db, row, before):
        before = None
    if change.made or (before is None and row.slug is not None and not row.flipped):
        db.delete(row)
    else:
        row.document_id = before
        if change.origin is not None:
            row.origin = change.origin
        if before is not None:
            store.set_listed(db, before)
    db.flush()
