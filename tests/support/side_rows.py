"""A session with a side branch left behind, over the real chat graph."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.models import AgentMessage, MessageStatus
from pypsa_app.backend.services.assistant import graph
from pypsa_app.backend.services.assistant.side_branch import Opened, open_branch

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session


def spawn_open(db: Session, session_id: uuid.UUID, step_id: str = "s1") -> Opened:
    """Open a diagnosis branch from `step_id`, left open as a dead worker would."""
    opened = open_branch(
        db,
        graph.chat_graph(),
        session_id,
        step_id,
        "diagnosis",
        {"run_id": "r1"},
        None,
    )
    assert isinstance(opened, Opened)
    return opened


def add_side_row(db: Session, session_id: uuid.UUID, opened: Opened) -> AgentMessage:
    """File a completed row on the side branch's step and return it."""
    row = AgentMessage(
        session_id=session_id,
        role="assistant",
        step_id=opened.step_id,
        parts={},
        status=MessageStatus.COMPLETE,
        model_messages=[{"kind": "response"}],
    )
    db.add(row)
    db.flush()
    graph.chat_engine(db).open(str(session_id)).append(
        opened.step_id, {"message_id": str(row.id)}
    )
    return row
