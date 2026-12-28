"""The assistant's context graph: its folder, its engine and the session's step."""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

from contextgraph import Engine, Graph, load_graph
from pypsa_app.backend.schemas.agent import GraphNode, MessageStep
from pypsa_app.backend.services.assistant.graph_store import (
    DbSessionStore,
    MessageThreads,
)
from pypsa_app.backend.services.study.facts import change_path, study_facts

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


def start_document(db: Session, session_id: uuid.UUID) -> str:
    """Start the session's document at `CHAT` and return its step id.

    The session row must be flushed already.
    """
    session = chat_engine(db).start(CHAT, session_id=str(session_id))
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


def main_step_ids(db: Session, session_id: uuid.UUID) -> frozenset[str]:
    """Return the steps on the session's `main` branch, which the transcript shows."""
    return frozenset(chat_engine(db).open(str(session_id)).branch(MAIN).step_ids)


def _graph_node(node_id: str) -> GraphNode:
    return GraphNode(id=node_id, title=chat_graph().node(node_id).title)


def _next_node(node_id: str) -> GraphNode | None:
    """Return the first titled target of the titled node's conditional edges."""
    # Two exclusive edges leave scoping, so their order does not name the next.
    if node_id == "study_scope":
        return _graph_node("study_change" if change_path() else "study_bundle")
    # Its edges lead back the way the study came, so it waits for no stage.
    if node_id == "study_results":
        return None
    node = chat_graph().node(node_id)
    if node.title is None:
        return None
    targets = (_graph_node(e.target) for e in node.next if e.when is not None)
    return next((target for target in targets if target.title is not None), None)


def message_steps(db: Session, session_id: uuid.UUID) -> dict[str, MessageStep]:
    """Return the steps on the session's `main` branch, as messages show them."""
    state = chat_engine(db).open(str(session_id)).state
    steps = {}
    for step_id in state.branches[MAIN].step_ids:
        node_id = state.steps[step_id].node_id
        steps[step_id] = MessageStep(
            id=step_id, node=_graph_node(node_id), next=_next_node(node_id)
        )
    return steps


def fail_stale_branches(db: Session, session_id: uuid.UUID, step_id: str) -> None:
    """Fail every open blocking branch `step_id` spawned, as its turn stopped.

    A worker that died mid-spawn left such a branch. The caller holds the write
    transaction and commits.
    """
    # Deferred, the walk module imports this one.
    from pypsa_app.backend.services.assistant.walk import record_branch  # noqa: PLC0415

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
            record_branch(db, session, chat_graph(), current.id)
