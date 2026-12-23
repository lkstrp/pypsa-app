"""Document rows and their versions. No commit and no access check."""

from __future__ import annotations

import re
from datetime import timedelta
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import defer

from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.models import Document, DocumentVersion, utcnow
from pypsa_app.backend.services.documents.kinds import KINDS

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence

    from pydantic import BaseModel
    from sqlalchemy.engine import CursorResult
    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.documents import DocumentKind

__all__ = ["add", "append", "current", "dump", "get", "lock", "versions_of"]

# An autosave replaces the autosave before it while both sit inside this window.
THIN_WINDOW = timedelta(minutes=10)
_SLUG_MAX = 240
_SLUG_ATTEMPTS = 3


def dump(body: BaseModel) -> dict[str, Any]:
    """Return the JSON form of a body, as stored."""
    return body.model_dump(mode="json")


def _slug_base(name: str) -> str:
    """Return the kebab-case slug of a name, ``report`` when nothing is left."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:_SLUG_MAX].strip("-")
    return slug or "report"


def _free_slug(db: Session, project_id: uuid.UUID, kind: str, base: str) -> str:
    """Return ``base``, or its lowest free ``-2``, ``-3``, ... suffix in the project."""
    taken = set(
        db.scalars(
            select(Document.slug).where(
                Document.project_id == project_id,
                Document.kind == kind,
                Document.slug.startswith(base),
            )
        )
    )
    if base not in taken:
        return base
    n = 2
    while f"{base}-{n}" in taken:
        n += 1
    return f"{base}-{n}"


def add(
    db: Session,
    project_id: uuid.UUID,
    kind: DocumentKind,
    name: str,
    body: BaseModel,
    *,
    author_id: uuid.UUID | None,
    message_id: uuid.UUID | None = None,
) -> Document:
    """Add a document with its version 1, flushed so the id exists.

    A report's slug derives from its name, suffixed on a collision in the project.
    """
    base = _slug_base(name) if KINDS[kind].slugged else None
    for attempt in range(_SLUG_ATTEMPTS):
        document = Document(
            project_id=project_id,
            kind=kind,
            name=name,
            slug=None if base is None else _free_slug(db, project_id, kind, base),
        )
        try:
            with db.begin_nested():
                db.add(document)
                db.flush()
        except IntegrityError:
            if attempt == _SLUG_ATTEMPTS - 1:
                raise
        else:
            db.add(
                DocumentVersion(
                    document_id=document.id,
                    number=1,
                    body=dump(body),
                    author_id=author_id,
                    by_assistant=message_id is not None,
                    message_id=message_id,
                    created_at=utcnow(),
                )
            )
            db.flush()
            return document
    raise AssertionError  # pragma: no cover


def get(
    db: Session,
    project_id: uuid.UUID,
    document_id: uuid.UUID,
    kind: DocumentKind | None = None,
) -> Document:
    """Return the project's document, else `NotFoundError`."""
    query = select(Document).where(
        Document.id == document_id, Document.project_id == project_id
    )
    if kind is not None:
        query = query.where(Document.kind == kind)
    document = db.scalars(query).first()
    if document is None:
        msg = "Document not found"
        raise NotFoundError(msg)
    return document


def current(db: Session, ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, DocumentVersion]:
    """Return the highest version of each document in ``ids``."""
    if not ids:
        return {}
    newest = (
        select(DocumentVersion.document_id, func.max(DocumentVersion.number).label("n"))
        .where(DocumentVersion.document_id.in_(ids))
        .group_by(DocumentVersion.document_id)
        .subquery()
    )
    rows = db.scalars(
        select(DocumentVersion).join(
            newest,
            (DocumentVersion.document_id == newest.c.document_id)
            & (DocumentVersion.number == newest.c.n),
        )
    )
    return {v.document_id: v for v in rows}


def versions_of(db: Session, document_id: uuid.UUID) -> list[DocumentVersion]:
    """Return a document's versions, newest first. A body loads when it is read."""
    return list(
        db.scalars(
            select(DocumentVersion)
            .options(defer(DocumentVersion.body))
            .where(DocumentVersion.document_id == document_id)
            .order_by(DocumentVersion.number.desc())
        )
    )


def lock(db: Session, document_id: uuid.UUID) -> Document:
    """Take the document row's write lock and return it, fresh.

    A no-op ``UPDATE`` holding the row lock (Postgres) or write lock (SQLite) until
    the transaction ends. Raises `NotFoundError` when the document is gone.
    """
    hit = cast(
        "CursorResult[Any]",
        db.execute(
            update(Document)
            .where(Document.id == document_id)
            .values(name=Document.name)
        ),
    ).rowcount
    document = (
        db.scalars(
            select(Document)
            .where(Document.id == document_id)
            .execution_options(populate_existing=True)
        ).first()
        if hit
        else None
    )
    if document is None:
        db.rollback()
        msg = "Document not found"
        raise NotFoundError(msg)
    return document


def _thin(db: Session, newest: DocumentVersion, author_id: uuid.UUID | None) -> None:
    """Delete ``newest`` when the autosave landing on it makes it redundant.

    Only an autosave by the same author goes, and not version 1. It must be under
    ten minutes old and itself made under ten minutes after the version before it.
    """
    if not newest.autosave or newest.number == 1 or newest.author_id != author_id:
        return
    now = utcnow()
    if now - newest.created_at >= THIN_WINDOW:
        return
    before = db.scalar(
        select(DocumentVersion.created_at)
        .where(
            DocumentVersion.document_id == newest.document_id,
            DocumentVersion.number < newest.number,
        )
        .order_by(DocumentVersion.number.desc())
        .limit(1)
    )
    if before is not None and newest.created_at - before < THIN_WINDOW:
        db.delete(newest)


def append(
    db: Session,
    document: Document,
    body: BaseModel,
    *,
    author_id: uuid.UUID | None,
    message_id: uuid.UUID | None = None,
    autosave: bool = False,
) -> DocumentVersion:
    """Add the next version of ``document``; the caller holds its lock.

    A message marks the version as made by the assistant. Numbers are never reused.
    """
    newest = db.scalars(
        select(DocumentVersion)
        .where(DocumentVersion.document_id == document.id)
        .order_by(DocumentVersion.number.desc())
        .limit(1)
    ).one()
    if autosave:
        _thin(db, newest, author_id)
    version = DocumentVersion(
        document_id=document.id,
        number=newest.number + 1,
        body=dump(body),
        author_id=author_id,
        by_assistant=message_id is not None,
        message_id=message_id,
        autosave=autosave,
        created_at=utcnow(),
    )
    db.add(version)
    db.flush()
    return version
