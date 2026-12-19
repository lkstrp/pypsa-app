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
MAIN = "main"
STALE_BRANCH_NOTE = "the turn that ran it stopped"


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


def main_step_ids(db: Session, session_id: uuid.UUID) -> frozenset[str]:
    """Return the steps on the session's `main` branch, which the transcript shows."""
    return frozenset(chat_engine(db).open(str(session_id)).branch(MAIN).step_ids)


def fail_stale_branches(db: Session, session_id: uuid.UUID, step_id: str) -> None:
    """Fail every open blocking branch `step_id` spawned, as its turn stopped.

    A worker that died mid-spawn left such a branch. The caller holds the write
    transaction and commits.
    """
    session = chat_engine(db).open(str(session_id))
    for branch in sorted(session.state.branches.values(), key=lambda b: b.id):
        # Failing a branch ends its descendants, so each is looked up afresh.
        current = session.branch(branch.id)
        if (
            current.spawning_step_id == step_id
            and current.blocking
            and current.report is None
        ):
            session.fail(current.id, STALE_BRANCH_NOTE)
