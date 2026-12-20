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
from pypsa_app.backend.services.study.facts import study_facts

if TYPE_CHECKING:
    import uuid
    from collections.abc import Mapping

    from sqlalchemy.orm import Session

GRAPH_DIR: Path = Path(__file__).parents[2] / "graph"
CHAT = "chat"
STUDY_ENTRY = "study_scope"
MAIN = "main"
STALE_BRANCH_NOTE = "the turn that ran it stopped"


@cache
def chat_graph() -> Graph:
    """Return the loaded graph, checked once per process."""
    return load_graph(GRAPH_DIR)


def chat_engine(db: Session, graph: Graph | None = None) -> Engine:
    """Return an engine over `db`, whose stores work inside its transaction.

    `graph` defaults to the chat graph, tests pass their own.
    """
    return Engine(
        graph or chat_graph(),
        DbSessionStore(db),
        facts=study_facts(db),
        threads=MessageThreads(db),
    )


def is_study_node(node_id: str) -> bool:
    """Whether the node holds the study's specs tools, so it is a study node."""
    return "study_specs" in chat_graph().node(node_id).tools


def start_document(
    db: Session,
    session_id: uuid.UUID,
    entry: str = CHAT,
    fields: Mapping[str, object] | None = None,
) -> str:
    """Start the session's document at `entry` and return its step id.

    `fields` is what the entry node receives. The session row must be flushed
    already.
    """
    session = chat_engine(db).start(entry, fields, session_id=str(session_id))
    return session.holder()


def fork_document(
    db: Session, source_id: uuid.UUID, step_id: str, session_id: uuid.UUID
) -> str:
    """Start the fork's document on a copy of the source's step, return its step id."""
    forked = chat_engine(db).fork(str(source_id), step_id, session_id=str(session_id))
    return forked.holder()


def current_step(db: Session, session_id: uuid.UUID) -> str:
    """Return the step the session's next row belongs to."""
    return chat_engine(db).open(str(session_id)).holder()


def current_node(db: Session, session_id: uuid.UUID) -> str:
    """Return the node the session's current step runs."""
    session = chat_engine(db).open(str(session_id))
    return session.step(session.holder()).node_id


def step_in_study(db: Session, session_id: uuid.UUID, step_id: str) -> bool:
    """Whether `step_id` of the session's document runs a study node."""
    session = chat_engine(db).open(str(session_id))
    return is_study_node(session.step(step_id).node_id)


def in_study(db: Session, session_id: uuid.UUID) -> bool:
    """Whether the session's current step runs a study node."""
    return step_in_study(db, session_id, current_step(db, session_id))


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
