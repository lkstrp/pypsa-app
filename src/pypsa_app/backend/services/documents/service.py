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
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    Document,
    DocumentVersion,
    ProjectRole,
    utcnow,
)
from pypsa_app.backend.schemas.address import DOCUMENT_KINDS
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.schemas.documents import ReportBody
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.boards.rows import is_placed
from pypsa_app.backend.services.boards.undo import take_back
from pypsa_app.backend.services.documents import reports, responses, store
from pypsa_app.backend.services.documents.citations import settle
from pypsa_app.backend.services.documents.holders import HOLDERS
from pypsa_app.backend.services.documents.kinds import KINDS, NAME_MAX, name_after
from pypsa_app.backend.services.documents.report_uses import report_uses

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence

    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.address import Address
    from pypsa_app.backend.schemas.boards import RowChange
    from pypsa_app.backend.schemas.documents import (
        DocumentKind,
        DocumentListItem,
        DocumentResponse,
        VersionInfo,
    )
    from pypsa_app.backend.services.access.policy import Access

__all__ = [
    "DocumentConflictError",
    "create",
    "delete",
    "delete_unlisted_of_session",
    "duplicate",
    "keep",
    "list_documents",
    "read",
    "resolve",
    "restore",
    "save",
    "versions",
    "write_version",
]

logger = logging.getLogger(__name__)

# The kinds one tab draws, which a reply may make unlisted.
_ITEM_KINDS = ("chart", "table")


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
    name: str | None,
    body: BaseModel | Mapping[str, Any] | None,
    *,
    message_id: uuid.UUID | None = None,
    listed: bool = True,
) -> DocumentResponse:
    """Create a document with its first version.

    A missing body is the kind's empty one, a missing name the one the body implies.
    Not every kind has them.
    """
    require(access, ProjectRole.EDITOR)
    if body is None:
        empty = KINDS[kind].empty
        if empty is None:
            msg = f"A {kind} needs a body."
            raise UnprocessableError(msg)
        body = empty()
    checked = _checked_body(kind, body)
    if name is None and (name := KINDS[kind].derived_name(checked)) is None:
        msg = f"A {kind} needs a name."
        raise UnprocessableError(msg)
    _checked_name(name)
    store.hold_message(db, message_id)
    if isinstance(checked, ReportBody):
        checked = settle(db, access, checked, previous=None, message_id=message_id)
    document = store.add(
        db,
        access.project.id,
        kind,
        name,
        checked,
        author_id=access.user.id,
        message_id=message_id,
        listed=listed,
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
    """Return the document at ``version``, the newest by default.

    An older version takes its own body's name if the document's name follows its body.
    """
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
    kind = cast("DocumentKind", document.kind)
    before, after = (KINDS[kind].body.model_validate(v.body) for v in (newest, found))
    name = name_after(kind, document.name, before, after)
    shown = responses.response(db, access, document, found)
    return shown.model_copy(update={"name": name})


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
    store.hold_message(db, message_id)
    document = store.lock(db, document_id)
    newest = _current(db, document)
    if newest.number != version:
        refusal = DocumentConflictError(
            responses.response(db, access, document, newest)
        )
        db.rollback()
        raise refusal
    if isinstance(checked, ReportBody):
        checked = settle(
            db,
            access,
            checked,
            previous=ReportBody.model_validate(newest.body),
            message_id=message_id,
        )
    saved = newest
    if checked is None:
        _rename(document, name, message_id)
    else:
        try:
            saved = write_version(
                db,
                access,
                document,
                checked,
                message_id=message_id,
                name=name,
                autosave=autosave,
            )
        except Exception:
            db.rollback()
            raise
    db.commit()
    return responses.response(db, access, document, saved)


def _rename(document: Document, name: str | None, message_id: uuid.UUID | None) -> None:
    """Set a new name, marking one a user gave."""
    if name is not None and name != document.name:
        document.name = name
        if message_id is None:
            document.renamed_at = utcnow()


def write_version(
    db: Session,
    access: Access,
    document: Document,
    body: BaseModel,
    *,
    message_id: uuid.UUID | None,
    name: str | None = None,
    autosave: bool = False,
) -> DocumentVersion:
    """Make `body` the newest version of the locked `document`. No commit.

    A body that a board showing the document would not take is refused, and one equal
    to the newest adds no version. Without a `name`, a derived one follows the body.
    """
    require(access, ProjectRole.EDITOR)
    for holder in HOLDERS:
        holder.check(db, access, document.id, body)
    kind = cast("DocumentKind", document.kind)
    saved = _current(db, document)
    if store.dump(body) != saved.body:
        if name is None:
            before = KINDS[kind].body.model_validate(saved.body)
            name = name_after(kind, document.name, before, body)
        saved = store.append(
            db,
            document,
            body,
            author_id=access.user.id,
            message_id=message_id,
            autosave=autosave,
        )
    _rename(document, name, message_id)
    return saved


def versions(db: Session, access: Access, document_id: uuid.UUID) -> list[VersionInfo]:
    """Return the document's versions, newest first."""
    require(access, ProjectRole.VIEWER)
    store.get(db, access.project.id, document_id)
    return responses.version_infos(db, access, store.versions_of(db, document_id))


def restore(
    db: Session, access: Access, document_id: uuid.UUID, number: int
) -> DocumentResponse:
    """Append version ``number``'s body as a new version, by the restoring user.

    A body that a board showing the document would not take is refused.
    """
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
    spec = KINDS[kind].body
    restored = spec.model_validate(old.body)
    if isinstance(restored, ReportBody):
        restored = settle(
            db,
            access,
            restored,
            previous=ReportBody.model_validate(newest.body),
            message_id=None,
        )
    try:
        for holder in HOLDERS:
            holder.check(db, access, document.id, restored)
    except Exception:
        db.rollback()
        raise
    saved = newest
    if store.dump(restored) != newest.body:
        document.name = name_after(
            kind, document.name, spec.model_validate(newest.body), restored
        )
        saved = store.append(db, document, restored, author_id=access.user.id)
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


def keep(db: Session, access: Access, document_id: uuid.UUID) -> DocumentResponse:
    """List a document for good, so that undo does not take it out again."""
    require(access, ProjectRole.EDITOR)
    store.get(db, access.project.id, document_id)
    document = store.lock(db, document_id)
    store.set_listed(db, document_id)
    document.kept = True
    db.commit()
    return responses.response(db, access, document, _current(db, document))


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


def delete_unlisted_of_session(db: Session, session_id: uuid.UUID) -> None:
    """Delete the unlisted documents that only this chat session wrote. No commit.

    Call it before the session is deleted, which clears the versions' message ids.
    A session writes into its own project alone, so only that one is searched.
    """
    messages = select(AgentMessage.id).where(AgentMessage.session_id == session_id)
    # A running turn cannot add a version under a locked message, so the read below
    # misses no document.
    db.execute(messages.order_by(AgentMessage.id).with_for_update())
    ids = sorted(
        db.scalars(
            select(Document.id)
            .join(DocumentVersion, DocumentVersion.document_id == Document.id)
            .join(AgentSession, AgentSession.project_id == Document.project_id)
            .where(
                AgentSession.id == session_id,
                Document.listed.is_(False),
                DocumentVersion.message_id.in_(messages),
            )
            .distinct()
        )
    )
    locked = [d for i in ids if (d := store.try_lock(db, i)) is not None]
    for document in locked:
        from_elsewhere = select(DocumentVersion.number).where(
            DocumentVersion.document_id == document.id,
            DocumentVersion.message_id.is_(None)
            | DocumentVersion.message_id.not_in(messages),
        )
        if not document.listed and db.scalar(from_elsewhere.limit(1)) is None:
            _delete(db, document)


def _is_used(db: Session, access: Access, document: Document) -> bool:
    """Return whether a user kept the item or a board or a report shows it."""
    return (
        document.kept
        or is_placed(db, document.id)
        or bool(report_uses(db, access.project, document.id, ()))
    )


def _changed_since(db: Session, document: Document, message_id: uuid.UUID) -> bool:
    """Return whether the document was written or renamed after the message."""
    newest = _current(db, document)
    renamed = document.renamed_at
    return newest.message_id != message_id or (
        renamed is not None and renamed > newest.created_at
    )


def undo_message(
    db: Session,
    access: Access,
    message_id: uuid.UUID,
    *,
    rows: Sequence[RowChange] = (),
    shown: Collection[uuid.UUID] = (),
) -> list[uuid.UUID]:
    """Take back what a reply wrote and return the documents it kept. No commit.

    `rows` are the board rows the reply changed. A document whose newest version is
    not the message's, or that was renamed since, is kept, and so are the rows
    pointing to it. A report or map made by the message alone is deleted. Any other
    with older versions gets a new one with the body from below the message's newest
    run, by the undoing user. A chart or table made by the message alone is kept when
    a user kept it or a board or a report still uses it, else it stays unlisted when
    the reply shows it (`shown`) and is deleted when not. An earlier one the message
    listed leaves the list again, unless it is used so or was changed since. A document
    deleted meanwhile is skipped.
    """
    require(access, ProjectRole.EDITOR)
    # A lock that finds its document gone rolls back, so nothing is written before.
    earlier = [change.before for change in rows if change.before is not None]
    documents = _lock_written(db, access.project.id, message_id, earlier)
    kept = [d.id for d in documents if _changed_since(db, d, message_id)]
    for change in reversed(rows):
        if change.after not in kept:
            take_back(db, access.project.id, change)
    open_ = [d for d in documents if d.id not in kept]
    for document in open_:
        if document.kind not in _ITEM_KINDS and not _put_back(
            db, access, document, message_id
        ):
            _delete(db, document)
    # The uses of an item are read once the reports are back.
    db.flush()
    written = {d.id for d in documents}
    for document in _listed_by(db, access.project.id, message_id):
        changed = (
            document.id in kept
            if document.id in written
            else _touched_after(db, document, message_id)
        )
        if not changed and not _is_used(db, access, document):
            store.set_listed(db, document.id, listed=False)
    for document in open_:
        if document.kind not in _ITEM_KINDS or _put_back(
            db, access, document, message_id
        ):
            continue
        if _is_used(db, access, document):
            kept.append(document.id)
        elif document.id in shown:
            store.set_listed(db, document.id, listed=False)
        else:
            _delete(db, document)
    return kept


def _put_back(
    db: Session, access: Access, document: Document, message_id: uuid.UUID
) -> bool:
    """Append the body from below the message's newest run, False if there is none."""
    history = store.versions_of(db, document.id)
    below = next((v for v in history if v.message_id != message_id), None)
    if below is None:
        return False
    kind = cast("DocumentKind", document.kind)
    spec = KINDS[kind].body
    before, after = (
        spec.model_validate(history[0].body),
        spec.model_validate(below.body),
    )
    document.name = name_after(kind, document.name, before, after)
    # The message id lets deleting the conversation take an unlisted item along.
    marked = kind in _ITEM_KINDS and not document.listed
    store.append(
        db,
        document,
        after,
        author_id=access.user.id,
        message_id=message_id if marked else None,
    )
    return True


def _listed_by(
    db: Session, project_id: uuid.UUID, message_id: uuid.UUID
) -> list[Document]:
    """Return the project's documents that the message's writes listed."""
    query = select(Document).where(
        Document.project_id == project_id,
        Document.listed_by_message_id == message_id,
    )
    return list(db.scalars(query.order_by(Document.id)))


def _touched_after(db: Session, document: Document, message_id: uuid.UUID) -> bool:
    """Return whether an item the message did not write was changed since it began."""
    began = db.scalars(
        select(AgentMessage.created_at).where(AgentMessage.id == message_id)
    ).one()
    renamed = document.renamed_at
    return _current(db, document).created_at > began or (
        renamed is not None and renamed > began
    )


def _lock_written(
    db: Session,
    project_id: uuid.UUID,
    message_id: uuid.UUID,
    also: Collection[uuid.UUID] = (),
) -> list[Document]:
    """Lock the documents the message wrote or listed, and `also`.

    One pass in id order. Only the written ones are returned.
    """
    while True:
        written = set(
            db.scalars(
                select(DocumentVersion.document_id).where(
                    DocumentVersion.message_id == message_id
                )
            )
        )
        ids = sorted(
            db.scalars(
                select(Document.id).where(
                    Document.id.in_([*written, *also])
                    | (Document.listed_by_message_id == message_id),
                    Document.project_id == project_id,
                )
            )
        )
        try:
            locked = [store.lock(db, document_id) for document_id in ids]
        except NotFoundError:
            # The lock rolled back, so the survivors are listed and locked again.
            continue
        return [d for d in locked if d.id in written]
