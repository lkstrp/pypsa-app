"""Board rows as the merge reads them: with the chart document each one shows."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, NamedTuple

from sqlalchemy import select

from pypsa_app.backend.models import Document, DocumentVersion
from pypsa_app.backend.models.boards import EntryOrigin
from pypsa_app.backend.schemas.documents import ChartBody
from pypsa_app.backend.services.documents import store

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import BoardEntry
    from pypsa_app.backend.schemas.charts import ChartDefinition

__all__ = ["Stored", "StoredRow", "read_stored"]


@dataclass(frozen=True)
class StoredRow:
    """A board row with what its chart document currently holds.

    A row without a `document` flips its slot, or is an appended one whose chart
    was deleted.
    """

    id: uuid.UUID
    slug: str | None
    position: int
    origin: EntryOrigin
    document: uuid.UUID | None = None
    version: int | None = None
    name: str | None = None
    definition: ChartDefinition | None = None
    caption: str | None = None


class Stored(NamedTuple):
    """One read of a board's rows, with the documents they point to."""

    rows: list[StoredRow]
    documents: list[Document]
    versions: dict[uuid.UUID, DocumentVersion]


def _adjusted(
    db: Session, versions: dict[uuid.UUID, DocumentVersion]
) -> set[uuid.UUID]:
    """Return the documents whose current body is not the one they were made with."""
    later = {i: v.body for i, v in versions.items() if v.number > 1}
    if not later:
        return set()
    first = db.scalars(
        select(DocumentVersion).where(
            DocumentVersion.document_id.in_(later), DocumentVersion.number == 1
        )
    )
    return {v.document_id for v in first if v.body != later[v.document_id]}


def read_stored(db: Session, entries: Sequence[BoardEntry]) -> Stored:
    """Return `entries` with the current version of the document each one points to."""
    ids = {e.document_id for e in entries if e.document_id is not None}
    documents = (
        {d.id: d for d in db.scalars(select(Document).where(Document.id.in_(ids)))}
        if ids
        else {}
    )
    versions = store.current(db, list(documents))
    adjusted = _adjusted(db, versions)
    rows: list[StoredRow] = []
    for entry in entries:
        document = documents.get(entry.document_id) if entry.document_id else None
        if document is None:
            rows.append(StoredRow(entry.id, entry.slug, entry.position, entry.origin))
            continue
        version = versions[document.id]
        body = ChartBody.model_validate(version.body)
        rows.append(
            StoredRow(
                entry.id,
                entry.slug,
                entry.position,
                EntryOrigin.ADJUSTED if document.id in adjusted else entry.origin,
                document.id,
                version.number,
                document.name,
                body.definition,
                body.caption,
            )
        )
    return Stored(rows, list(documents.values()), versions)
