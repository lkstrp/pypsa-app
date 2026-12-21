"""Settled turns stored the way a finished turn writes them, record and card."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.models import AgentMessage, MessageStatus
from pypsa_app.backend.schemas.agent import AgentMessageParts, MessagePart, TextPart

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession
    from pypsa_app.backend.schemas.agent import ChangedFileEntry
    from pypsa_app.backend.services.assistant.turn_changes import TurnChanges


def add_prompt(db: Session, session: AgentSession) -> AgentMessage:
    prompt = AgentMessage(
        session_id=session.id,
        role="user",
        parts=AgentMessageParts(parts=[TextPart(type="text", text="q")]).model_dump(
            mode="json"
        ),
        status=MessageStatus.COMPLETE,
    )
    db.add(prompt)
    db.commit()
    return prompt


def add_reply(
    db: Session,
    prompt: AgentMessage,
    changes: TurnChanges | None,
    *,
    trees: tuple[str, str] | None = None,
    files: list[ChangedFileEntry] | None = None,
    status: MessageStatus = MessageStatus.COMPLETE,
    restorable: bool = True,
) -> AgentMessage:
    """A reply to ``prompt`` carrying ``changes`` as its record and final card."""
    parts: list[MessagePart] = [TextPart(type="text", text="done")]
    if changes is not None:
        card = changes.card(
            db,
            files or [],
            trees[0] if trees else None,
            trees[1] if trees else None,
            restorable=restorable and trees is not None,
            live=False,
        )
        if card is not None:
            parts.append(card)
    row = AgentMessage(
        session_id=prompt.session_id,
        role="assistant",
        parts=AgentMessageParts(parts=parts).model_dump(mode="json"),
        status=status,
        prompt_id=prompt.id,
        turn_changes=changes.to_record() if changes is not None else None,
    )
    db.add(row)
    db.commit()
    return row
