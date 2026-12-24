"""Build document responses from rows: authors, chat origins and bodies."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from pydantic import TypeAdapter
from sqlalchemy import select

from pypsa_app.backend.models import AgentMessage, AgentSession, User
from pypsa_app.backend.schemas.auth import UserPublicResponse
from pypsa_app.backend.schemas.documents import (
    ChatOrigin,
    DocumentListItem,
    DocumentResponse,
    VersionInfo,
)
from pypsa_app.backend.services.access.policy import resolved_role
from pypsa_app.backend.services.documents.kinds import KINDS

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Document, DocumentVersion
    from pypsa_app.backend.schemas.documents import DocumentKind
    from pypsa_app.backend.services.access.policy import Access

__all__ = ["address_of", "list_items", "response", "version_infos"]

_RESPONSE: TypeAdapter[DocumentResponse] = TypeAdapter(DocumentResponse)


def address_of(kind: str, document_id: uuid.UUID) -> str:
    """Return the address of a document, `<kind>:<id>`."""
    return f"{kind}:{document_id}"


def version_infos(
    db: Session, access: Access, versions: Sequence[DocumentVersion]
) -> list[VersionInfo]:
    """Return the versions' info, in order.

    A version's chat shows while its message exists. The ids show only to the owner
    of the conversation, and only in its own project. In a fork, a version from a
    message it did not copy still names the original's, whose chat it does not have.
    """
    author_ids = {v.author_id for v in versions if v.author_id is not None}
    authors = (
        {
            u.id: UserPublicResponse.model_validate(u)
            for u in db.scalars(select(User).where(User.id.in_(author_ids)))
        }
        if author_ids
        else {}
    )
    message_ids = {v.message_id for v in versions if v.message_id is not None}
    chats: dict[uuid.UUID, ChatOrigin] = {}
    if message_ids:
        rows = db.execute(
            select(
                AgentMessage.id,
                AgentSession.id,
                AgentSession.user_id,
                AgentSession.project_id,
                User.username,
            )
            .join(AgentSession, AgentMessage.session_id == AgentSession.id)
            .join(User, AgentSession.user_id == User.id)
            .where(AgentMessage.id.in_(message_ids))
        )
        for message_id, session_id, owner_id, project_id, username in rows:
            owned = owner_id == access.user.id and project_id == access.project.id
            chats[message_id] = ChatOrigin(
                by=username,
                session_id=session_id if owned else None,
                message_id=message_id if owned else None,
            )
    return [
        VersionInfo(
            number=v.number,
            author=authors.get(v.author_id) if v.author_id is not None else None,
            by_assistant=v.by_assistant,
            chat=chats.get(v.message_id) if v.message_id is not None else None,
            created_at=v.created_at,
        )
        for v in versions
    ]


def _fields(
    document: Document, version: DocumentVersion, info: VersionInfo, access: Access
) -> dict[str, object]:
    return {
        "id": document.id,
        "project_id": document.project_id,
        "kind": document.kind,
        "name": document.name,
        "slug": document.slug,
        "listed": document.listed,
        "address": address_of(document.kind, document.id),
        "version": info,
        "effective_role": resolved_role(access),
        "created_at": document.created_at,
        "updated_at": version.created_at,
    }


def list_items(
    db: Session,
    access: Access,
    documents: Sequence[Document],
    versions: dict[uuid.UUID, DocumentVersion],
) -> list[DocumentListItem]:
    """Return the list entries of ``documents``, each with its current version."""
    ordered = [versions[d.id] for d in documents]
    infos = version_infos(db, access, ordered)
    return [
        DocumentListItem.model_validate(_fields(d, v, info, access))
        for d, v, info in zip(documents, ordered, infos, strict=True)
    ]


def response(
    db: Session, access: Access, document: Document, version: DocumentVersion
) -> DocumentResponse:
    """Return ``document`` as of ``version``, with its typed body."""
    (info,) = version_infos(db, access, [version])
    kind = cast("DocumentKind", document.kind)
    body = KINDS[kind].body.model_validate(version.body)
    return _RESPONSE.validate_python(
        {**_fields(document, version, info, access), "body": body}
    )
