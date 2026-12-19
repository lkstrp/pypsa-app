"""The assistant's context graph: its folder, its engine and the session's step."""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

from contextgraph import Engine, Graph, load_graph
from pypsa_app.backend.services.assistant.graph_store import (
    DbSessionStore,
    MessageThreads,
)

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

GRAPH_DIR: Path = Path(__file__).parents[2] / "graph"
CHAT = "chat"


@cache
def chat_graph() -> Graph:
    """Return the loaded graph, checked once per process."""
    return load_graph(GRAPH_DIR)


def chat_engine(db: Session) -> Engine:
    """Return an engine over `db`, whose stores work inside its transaction."""
    return Engine(chat_graph(), DbSessionStore(db), threads=MessageThreads(db))


def start_document(db: Session, session_id: uuid.UUID) -> str:
    """Start the session's document at `chat` and return its step id.

    The session row must be flushed already.
    """
    session = chat_engine(db).start(CHAT, session_id=str(session_id))
    return session.holder()


def current_step(db: Session, session_id: uuid.UUID) -> str:
    """Return the step the session's next row belongs to."""
    return chat_engine(db).open(str(session_id)).holder()
