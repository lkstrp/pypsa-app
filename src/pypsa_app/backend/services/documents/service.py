"""Documents: create, read, save and the rest, behind the project's access."""

from __future__ import annotations

import logging
import uuid
from typing import TYPE_CHECKING, Any, cast

from pydantic import BaseModel, ValidationError
from sqlalchemy import select

from pypsa_app.backend.errors import (
    ConflictError,
    ErrorCode,
    NotFoundError,
    UnprocessableError,
)
from pypsa_app.backend.models import Document, DocumentVersion, ProjectRole, utcnow
from pypsa_app.backend.schemas.address import DOCUMENT_KINDS
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.documents import reports, responses, store
from pypsa_app.backend.services.documents.holders import HOLDERS
from pypsa_app.backend.services.documents.kinds import KINDS, NAME_MAX, name_after

if TYPE_CHECKING:
    from collections.abc import Mapping

    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.address import Address
    from pypsa_app.backend.schemas.documents import (
        DocumentKind,
        DocumentListItem,
        DocumentResponse,
        DocumentUse,
        VersionInfo,
    )
    from pypsa_app.backend.services.access.policy import Access

__all__ = [
    "DocumentConflictError",
    "create",
    "delete",
    "duplicate",
    "list_documents",
    "read",
    "resolve",
    "restore",
    "save",
    "uses",
    "versions",
]

logger = logging.getLogger(__name__)


class DocumentConflictError(ConflictError):
    """The document has a newer version than the save was made from."""

    code = ErrorCode.DOCUMENT_CONFLICT

    def __init__(self, current: DocumentResponse) -> None:
        super().__init__("The document changed since you opened it.")
        self.current = current

    def extras(self) -> dict[str, Any]:
        return {"document": self.current.model_dump(mode="json")}


def _checked_name(name: str) -> str:
    if not name.strip() or len(name) > NAME_MAX:
        msg = f"name must be 1 to {NAME_MAX} characters and not blank"
        raise UnprocessableError(msg)
    return name


def _checked_body(kind: DocumentKind, body: BaseModel | Mapping[str, Any]) -> BaseModel:
    """Return ``body`` as the kind's model, after the kind's check."""
    spec = KINDS[kind]
    if not isinstance(body, spec.body):
        try:
            body = spec.body.model_validate(body)
        except ValidationError as exc:
            msg = f"Invalid {kind} body: {exc.errors(include_url=False)[0]['msg']}"
            raise UnprocessableError(msg) from exc
    spec.check(body)
    return body


def _current(db: Session, document: Document) -> DocumentVersion:
    return store.current(db, [document.id])[document.id]


def create(
    db: Session,
    access: Access,
    kind: DocumentKind,
    name: str,
    body: BaseModel | Mapping[str, Any] | None,
    *,
    message_id: uuid.UUID | None = None,
) -> DocumentResponse:
    """Create a document with its first version.

    A missing body is the kind's empty one, which not every kind has.
    """
    require(access, ProjectRole.EDITOR)
    _checked_name(name)
    if body is None:
        empty = KINDS[kind].empty
        if empty is None:
            msg = f"A {kind} needs a body."
            raise UnprocessableError(msg)
        body = empty()
    checked = _checked_body(kind, body)
    document = store.add(
        db,
        access.project.id,
        kind,
        name,
        checked,
        author_id=access.user.id,
        message_id=message_id,
    )
    db.commit()
    logger.info(
        "Document created",
        extra={"document_id": str(document.id), "kind": kind},
    )
    return responses.response(db, access, document, _current(db, document))


def _missing_version(document: Document, number: int, newest: int) -> NotFoundError:
    address = responses.address_of(document.kind, document.id)
    msg = f"Address '{address}@{number}' names no version; the newest is {newest}."
    return NotFoundError(msg)


def read(
    db: Session, access: Access, document_id: uuid.UUID, version: int | None = None
) -> DocumentResponse:
    """Return the document at ``version``, the newest by default."""
    require(access, ProjectRole.VIEWER)
    document = store.get(db, access.project.id, document_id)
    newest = _current(db, document)
    if version is None or version == newest.number:
        return responses.response(db, access, document, newest)
    found = (
        db.get(DocumentVersion, (document_id, version))
        if version <= newest.number
        else None
    )
    if found is None:
        raise _missing_version(document, version, newest.number)
    return responses.response(db, access, document, found)


def resolve(db: Session, access: Access, address: Address) -> DocumentResponse:
    """Return the document an address names, `<kind>:<id|slug>[@<version>]`."""
    if address.kind not in DOCUMENT_KINDS:
        msg = (
            f"Address {str(address)!r} names no document; "
            f"valid kinds: {', '.join(DOCUMENT_KINDS)}."
        )
        raise UnprocessableError(msg)
    if address.section is not None or address.item is not None:
        msg = f"Address {str(address)!r} names a document, which has no sections."
        raise UnprocessableError(msg)
    kind = cast("DocumentKind", address.kind)
    try:
        document_id = uuid.UUID(address.id)
    except ValueError:
        if kind != "report":
            msg = f"Address {str(address)!r} must carry a document id."
            raise UnprocessableError(msg) from None
        require(access, ProjectRole.VIEWER)
        document_id = reports.resolve_slug(db, access, address.id).id
    document = read(db, access, document_id, address.version)
    if document.kind != kind:
        msg = "Document not found"
        raise NotFoundError(msg)
    return document


def list_documents(
    db: Session, access: Access, kind: DocumentKind
) -> list[DocumentListItem]:
    """Return the project's listed documents of ``kind``, most recently saved first."""
    require(access, ProjectRole.VIEWER)
    found = list(
        db.scalars(
            select(Document).where(
                Document.project_id == access.project.id,
                Document.kind == kind,
                Document.listed.is_(True),
            )
        )
    )
    newest = store.current(db, [d.id for d in found])
    found.sort(key=lambda d: (newest[d.id].created_at, d.created_at), reverse=True)
    return responses.list_items(db, access, found, newest)


def save(  # noqa: PLR0913 - one keyword per thing a save can carry
    db: Session,
    access: Access,
    document_id: uuid.UUID,
    *,
    version: int,
    kind: DocumentKind | None = None,
    name: str | None = None,
    body: BaseModel | Mapping[str, Any] | None = None,
    autosave: bool = False,
    message_id: uuid.UUID | None = None,
) -> DocumentResponse:
    """Save a name, a body or both, made from ``version``.

    A ``kind`` that is not the document's is refused, and so is a body that a board
    showing the document would not take.

    The row lock comes first, then the version is checked: a newer one raises
    `DocumentConflictError` with the current document and writes nothing. A body
    equal to the current one adds no version, and a name alone adds none.
    """
    require(access, ProjectRole.EDITOR)
    stored = cast("DocumentKind", store.get(db, access.project.id, document_id).kind)
    if kind is not None and kind != stored:
        msg = f"The document is a {stored}, not a {kind}."
        raise UnprocessableError(msg)
    kind = stored
    if name is not None:
        _checked_name(name)
    checked = None if body is None else _checked_body(kind, body)
    if checked is not None:
        for holder in HOLDERS:
            holder.check(db, access, document_id, checked)
    document = store.lock(db, document_id)
    newest = _current(db, document)
    if newest.number != version:
        refusal = DocumentConflictError(
            responses.response(db, access, document, newest)
        )
        db.rollback()
        raise refusal
    saved = newest
    if checked is not None and store.dump(checked) != newest.body:
        before = KINDS[kind].body.model_validate(newest.body)
        if name is None:
            name = name_after(kind, document.name, before, checked)
        saved = store.append(
            db,
            document,
            checked,
            author_id=access.user.id,
            message_id=message_id,
            autosave=autosave,
        )
    if name is not None and name != document.name:
        document.name = name
        if message_id is None:
            document.renamed_at = utcnow()
    db.commit()
    return responses.response(db, access, document, saved)


def versions(db: Session, access: Access, document_id: uuid.UUID) -> list[VersionInfo]:
    """Return the document's versions, newest first."""
    require(access, ProjectRole.VIEWER)
    store.get(db, access.project.id, document_id)
    return responses.version_infos(db, access, store.versions_of(db, document_id))


def restore(
    db: Session, access: Access, document_id: uuid.UUID, number: int
) -> DocumentResponse:
    """Append version ``number``'s body as a new version, by the restoring user."""
    require(access, ProjectRole.EDITOR)
    kind = cast("DocumentKind", store.get(db, access.project.id, document_id).kind)
    document = store.lock(db, document_id)
    newest = _current(db, document)
    old = (
        db.get(DocumentVersion, (document_id, number))
        if 1 <= number <= newest.number
        else None
    )
    if old is None:
        refusal = _missing_version(document, number, newest.number)
        db.rollback()
        raise refusal
    saved = newest
    if old.body != newest.body:
        spec = KINDS[kind].body
        document.name = name_after(
            kind,
            document.name,
            spec.model_validate(newest.body),
            spec.model_validate(old.body),
        )
        saved = store.append(
            db, document, spec.model_validate(old.body), author_id=access.user.id
        )
    db.commit()
    return responses.response(db, access, document, saved)


def duplicate(db: Session, access: Access, document_id: uuid.UUID) -> DocumentResponse:
    """Copy the document's current body into a new document named `<name> copy`."""
    require(access, ProjectRole.EDITOR)
    source = store.get(db, access.project.id, document_id)
    kind = cast("DocumentKind", source.kind)
    body = KINDS[kind].body.model_validate(_current(db, source).body)
    copy = store.add(
        db,
        access.project.id,
        kind,
        f"{source.name} copy"[:NAME_MAX],
        body,
        author_id=access.user.id,
    )
    db.commit()
    return responses.response(db, access, copy, _current(db, copy))


def _delete(db: Session, document: Document) -> None:
    for holder in HOLDERS:
        holder.release(db, document.id)
    db.delete(document)


def delete(db: Session, access: Access, document_id: uuid.UUID) -> MessageResponse:
    """Delete the document, its versions and the rows that point to it."""
    require(access, ProjectRole.EDITOR)
    found = store.get(db, access.project.id, document_id)
    document = store.lock(db, found.id)
    _delete(db, document)
    db.commit()
    return MessageResponse(message="Document deleted")


def uses(db: Session, access: Access, document_id: uuid.UUID) -> list[DocumentUse]:
    """Return where the document is used, one entry per place."""
    require(access, ProjectRole.VIEWER)
    document = store.get(db, access.project.id, document_id)
    address = responses.address_of(document.kind, document.id)
    return [use for h in HOLDERS for use in h.uses(db, access.project, address)]


def undo_message(db: Session, access: Access, message_id: uuid.UUID) -> list[uuid.UUID]:
    """Take back the documents a reply wrote and return those it left alone. No commit.

    Each document with a version of the message is locked in turn. One whose newest
    version is not the message's, or that was renamed since, is kept. One made by the
    message alone is deleted. Any other gets a new version with the body from below
    the message's newest run of versions, by the undoing user. A document deleted
    meanwhile is skipped.
    """
    require(access, ProjectRole.EDITOR)
    while True:
        ids = sorted(
            db.scalars(
                select(Document.id)
                .join(DocumentVersion, DocumentVersion.document_id == Document.id)
                .where(
                    DocumentVersion.message_id == message_id,
                    Document.project_id == access.project.id,
                )
                .distinct()
            )
        )
        try:
            documents = [store.lock(db, document_id) for document_id in ids]
        except NotFoundError:
            # The lock rolled back, so the survivors are listed and locked again.
            continue
        break
    kept: list[uuid.UUID] = []
    for document in documents:
        history = store.versions_of(db, document.id)
        renamed = document.renamed_at
        if history[0].message_id != message_id or (
            renamed is not None and renamed > history[0].created_at
        ):
            kept.append(document.id)
            continue
        below = next((v for v in history if v.message_id != message_id), None)
        if below is None:
            _delete(db, document)
            continue
        kind = cast("DocumentKind", document.kind)
        spec = KINDS[kind].body
        before, after = (
            spec.model_validate(history[0].body),
            spec.model_validate(below.body),
        )
        document.name = name_after(kind, document.name, before, after)
        store.append(db, document, after, author_id=access.user.id)
    return kept
