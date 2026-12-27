"""Where conversations show a document, in their messages and stage layouts."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Literal

from sqlalchemy import String, cast, select

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import AgentMessage, AgentSession, ProjectRole, User
from pypsa_app.backend.schemas.address import DOCUMENT_KINDS, Address
from pypsa_app.backend.schemas.agent import (
    AgentMessageParts,
    ChartPart,
    ChartRefPart,
    DocumentRefPart,
    LayoutPane,
    LayoutPart,
    TablePart,
    TextPart,
)
from pypsa_app.backend.schemas.directive import parse_chart_directives
from pypsa_app.backend.schemas.documents import DocumentUse
from pypsa_app.backend.services.access.policy import require

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.agent import LayoutNode, MessagePart, StageSurface
    from pypsa_app.backend.services.access.policy import Access

__all__ = ["chat_uses", "pinned_versions"]

type _Holder = Literal["chat", "layout"]


def _tabs(node: LayoutNode) -> Iterator[StageSurface]:
    if isinstance(node, LayoutPane):
        yield from node.tabs
        return
    for child in node.children:
        yield from _tabs(child.node)


def _document(text: str) -> tuple[uuid.UUID, int | None] | None:
    """Return the document `text` addresses and the version it pins, if any."""
    try:
        address = Address.parse(text)
        if address.kind not in DOCUMENT_KINDS or address.section is not None:
            return None
        return uuid.UUID(address.id), address.version
    except (UnprocessableError, ValueError):
        return None


def _addresses(part: MessagePart) -> Iterator[tuple[_Holder, str]]:
    """Yield each address `part` shows, and as which holder."""
    if isinstance(part, LayoutPart):
        for tab in _tabs(part.layout):
            yield "layout", f"{tab.kind}:{tab.id}"
    elif isinstance(part, DocumentRefPart):
        yield "chat", f"{part.kind}:{part.document_id}"
    elif isinstance(part, ChartPart | ChartRefPart | TablePart):
        yield "chat", str(part.address)


def pinned_versions(parts: dict | None) -> Iterator[tuple[uuid.UUID, int]]:
    """Yield each document version a message's stored parts pin."""
    for part in AgentMessageParts.model_validate(parts or {}).parts:
        if isinstance(part, TextPart):
            leaves = parse_chart_directives(part.text)
            shown = [leaf.attrs.get("address", "") for leaf in leaves]
        else:
            shown = [text for _, text in _addresses(part)]
        for text in shown:
            found = _document(text)
            if found is not None and found[1] is not None:
                yield found[0], found[1]


def chat_uses(
    db: Session,
    access: Access,
    document_id: uuid.UUID,
    *,
    session_id: uuid.UUID | None = None,
) -> list[DocumentUse]:
    """Return one use per conversation and holder, leaving out `session_id`.

    A use is pinned when everything in the conversation that shows the document is.
    """
    require(access, ProjectRole.VIEWER)
    query = (
        select(
            AgentMessage.parts,
            AgentSession.id,
            AgentSession.name,
            AgentSession.user_id,
            User.username,
        )
        .join(AgentSession, AgentMessage.session_id == AgentSession.id)
        .join(User, AgentSession.user_id == User.id)
        .where(
            AgentSession.project_id == access.project.id,
            AgentMessage.active.is_(True),
            cast(AgentMessage.parts, String).contains(str(document_id)),
        )
        .order_by(AgentSession.created_at, AgentSession.id)
    )
    if session_id is not None:
        query = query.where(AgentSession.id != session_id)
    found: dict[tuple[_Holder, uuid.UUID], DocumentUse] = {}
    for stored, chat_id, name, owner_id, username in db.execute(query):
        owned = owner_id == access.user.id
        for part in AgentMessageParts.model_validate(stored or {}).parts:
            for holder, address in _addresses(part):
                # A chart or table tab mirrors the document, so it is no use of its own.
                if holder == "layout" and address.startswith(("chart:", "table:")):
                    continue
                shown = _document(address)
                if shown is None or shown[0] != document_id:
                    continue
                pinned = shown[1] is not None
                use = found.setdefault(
                    (holder, chat_id),
                    DocumentUse(
                        holder=holder,
                        address=None,
                        title=name if owned else f"Chat by {username}",
                        pinned=True,
                        session_id=chat_id if owned else None,
                    ),
                )
                use.pinned = use.pinned and pinned
    return sorted(found.values(), key=lambda use: use.holder)
