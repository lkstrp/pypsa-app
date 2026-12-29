"""Document rows and their versions. No commit and no access check."""

from __future__ import annotations

import re
from datetime import timedelta
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import false, func, or_, select, tuple_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import defer

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.models import AgentMessage, Document, DocumentVersion, utcnow
from pypsa_app.backend.schemas.limits import json_bytes
from pypsa_app.backend.services.documents.kinds import KINDS

if TYPE_CHECKING:
    import uuid
    from collections.abc import Collection, Sequence

    from pydantic import BaseModel
    from sqlalchemy.engine import CursorResult
    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.documents import DocumentKind

__all__ = [
    "add",
    "append",
    "current",
    "dump",
    "get",
    "hold_message",
    "lock",
    "set_listed",
    "try_lock",
    "versions_at",
    "versions_of",
]

# The stored JSON of one version, whatever the kind.
DOCUMENT_BYTES_MAX = 1024 * 1024
# An autosave replaces the autosave before it while both sit inside this window.
THIN_WINDOW = timedelta(minutes=10)
_SLUG_MAX = 240
_SLUG_ATTEMPTS = 3
# The highest number the version column holds.
_NUMBER_MAX = 2**31 - 1


def dump(body: BaseModel) -> dict[str, Any]:
    """Return the JSON form of a body, as stored."""
    return body.model_dump(mode="json")


def _sized(kind: str, body: BaseModel) -> dict[str, Any]:
    """Return the body to store, refusing one over the size cap."""
    stored = dump(body)
    if json_bytes(stored) > DOCUMENT_BYTES_MAX:
        msg = f"A {kind} can be at most 1 MiB as JSON."
        raise UnprocessableError(msg)
    return stored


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


def add(  # noqa: PLR0913 - one keyword per column a new document takes
    db: Session,
    project_id: uuid.UUID,
    kind: DocumentKind,
    name: str,
    body: BaseModel,
    *,
    author_id: uuid.UUID | None,
    message_id: uuid.UUID | None = None,
    listed: bool = True,
) -> Document:
    """Add a document with its version 1, flushed so the id exists.

    A report's slug derives from its name, suffixed on a collision in the project.
    """
    stored = _sized(kind, body)
    base = _slug_base(name) if KINDS[kind].slugged else None
    # pysqlite begins a transaction only before a write, and a savepoint that opens
    # one itself commits on release, out of reach of the caller's rollback.
    db.execute(update(Document).where(false()).values(name=Document.name))
    for attempt in range(_SLUG_ATTEMPTS):
        document = Document(
            project_id=project_id,
            kind=kind,
            name=name,
            slug=None if base is None else _free_slug(db, project_id, kind, base),
            listed=listed,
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
                    body=stored,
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


def set_listed(
    db: Session,
    document_id: uuid.UUID,
    listed: bool = True,  # noqa: FBT001, FBT002 - the value being set
    *,
    message_id: uuid.UUID | None = None,
) -> None:
    """Put the document into its kind's list, or take it out.

    `message_id` is the reply that does it, noted unless the document is there already.
    """
    db.execute(
        update(Document)
        .where(Document.id == document_id, Document.listed != listed)
        .values(listed=listed, listed_by_message_id=message_id)
    )


def current(
    db: Session, ids: Sequence[uuid.UUID], *, bodies: bool = True
) -> dict[uuid.UUID, DocumentVersion]:
    """Return the highest version of each document in ``ids``.

    Without ``bodies`` they stay unread, and reading one raises.
    """
    if not ids:
        return {}
    newest = (
        select(DocumentVersion.document_id, func.max(DocumentVersion.number).label("n"))
        .where(DocumentVersion.document_id.in_(ids))
        .group_by(DocumentVersion.document_id)
        .subquery()
    )
    query = select(DocumentVersion).join(
        newest,
        (DocumentVersion.document_id == newest.c.document_id)
        & (DocumentVersion.number == newest.c.n),
    )
    if not bodies:
        query = query.options(defer(DocumentVersion.body, raiseload=True))
    rows = db.scalars(query)
    return {v.document_id: v for v in rows}


def versions_at(
    db: Session,
    project_id: uuid.UUID,
    kind: DocumentKind,
    wanted: Collection[tuple[uuid.UUID, int | None]],
) -> dict[tuple[uuid.UUID, int | None], tuple[bool, dict[str, Any]]]:
    """Return `listed` and the body of each wanted (document, version), in one query.

    A None version is the newest. What the project's `kind` documents do not have is
    left out.
    """
    pinned = [(i, n) for i, n in wanted if n is not None and n <= _NUMBER_MAX]
    unpinned = [i for i, n in wanted if n is None]
    version = tuple_(DocumentVersion.document_id, DocumentVersion.number)
    clauses = []
    if pinned:
        clauses.append(version.in_(pinned))
    if unpinned:
        newest = (
            select(DocumentVersion.document_id, func.max(DocumentVersion.number))
            .where(DocumentVersion.document_id.in_(unpinned))
            .group_by(DocumentVersion.document_id)
        )
        clauses.append(version.in_(newest))
    if not clauses:
        return {}
    rows = db.execute(
        select(
            Document.id, DocumentVersion.number, Document.listed, DocumentVersion.body
        )
        .join(DocumentVersion, DocumentVersion.document_id == Document.id)
        .where(Document.project_id == project_id, Document.kind == kind, or_(*clauses))
        .order_by(DocumentVersion.number)
    ).all()
    found = {(i, number): (listed, body) for i, number, listed, body in rows}
    # ascending, so the last number of a document is its newest
    last = {i: number for i, number, _, _ in rows}
    return {
        (i, n): found[key]
        for i, n in wanted
        if (key := (i, last.get(i) if n is None else n)) in found
    }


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


def hold_message(db: Session, message_id: uuid.UUID | None) -> None:
    """Keep the message a write is noted under from being deleted until it commits.

    Call it before the first document lock. Deleting a conversation locks its messages
    and then its documents, so the other order can deadlock with it.
    """
    if message_id is not None:
        db.execute(
            select(AgentMessage.id)
            .where(AgentMessage.id == message_id)
            .with_for_update(read=True, key_share=True)
        )


def try_lock(db: Session, document_id: uuid.UUID) -> Document | None:
    """Take the document row's write lock and return it fresh, or None when gone.

    A no-op ``UPDATE`` holding the row lock (Postgres) or write lock (SQLite) until
    the transaction ends.
    """
    hit = cast(
        "CursorResult[Any]",
        db.execute(
            update(Document)
            .where(Document.id == document_id)
            .values(name=Document.name)
        ),
    ).rowcount
    if not hit:
        return None
    return db.scalars(
        select(Document)
        .where(Document.id == document_id)
        .execution_options(populate_existing=True)
    ).first()


def lock(db: Session, document_id: uuid.UUID) -> Document:
    """`try_lock`, rolling back and raising `NotFoundError` when it is gone."""
    document = try_lock(db, document_id)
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
    stored = _sized(document.kind, body)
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
        body=stored,
        author_id=author_id,
        by_assistant=message_id is not None,
        message_id=message_id,
        autosave=autosave,
        created_at=utcnow(),
    )
    db.add(version)
    db.flush()
    return version
