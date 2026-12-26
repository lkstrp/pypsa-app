"""Settled turns stored the way a finished turn writes them, record and card."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.models import AgentMessage, MessageStatus
from pypsa_app.backend.schemas.agent import AgentMessageParts, MessagePart, TextPart
from pypsa_app.backend.services.assistant.turn_changes import TurnChanges

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession


def own_paths(*paths: str) -> TurnChanges:
    """A record whose tool calls changed ``paths`` just now."""
    changes = TurnChanges()
    changes.note_paths(paths)
    return changes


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
    status: MessageStatus = MessageStatus.COMPLETE,
    text: str = "done",
    completed_at: datetime | None = None,
) -> AgentMessage:
    """A reply to ``prompt`` carrying ``changes`` as its record and final card."""
    parts: list[MessagePart] = [TextPart(type="text", text=text)]
    if changes is not None:
        card = changes.card(db, live=False)
        if card is not None:
            parts.append(card)
    row = AgentMessage(
        session_id=prompt.session_id,
        role="assistant",
        parts=AgentMessageParts(parts=parts).model_dump(mode="json"),
        status=status,
        prompt_id=prompt.id,
        turn_changes=changes.to_record() if changes is not None else None,
        completed_at=completed_at,
    )
    db.add(row)
    db.commit()
    return row
