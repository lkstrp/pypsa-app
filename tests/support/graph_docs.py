"""Give every session row a test builds directly the document a created one gets.

Production creation paths call `start_document` right after the insert. Rows tests
add by hand skip it, so this flush hook starts the same document, as the engine
does. `tolerate_started_documents` then lets the creation paths find it there.
"""

from __future__ import annotations

import json
import uuid
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from contextgraph import Engine, InMemoryStore, SessionState
from pypsa_app.backend.models import AgentSession
from pypsa_app.backend.services.assistant import fork, graph
from pypsa_app.backend.services.assistant import session as session_service

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import UOWTransaction


@event.listens_for(Session, "before_flush")
def _start_documents(
    session: Session, _context: UOWTransaction, _instances: object
) -> None:
    for row in session.new:
        if isinstance(row, AgentSession) and row.graph_state is None:
            row.id = row.id or uuid.uuid4()
            state = (
                Engine(graph.chat_graph(), InMemoryStore())
                .start(graph.CHAT, session_id=str(row.id))
                .state
            )
            row.graph_state = state.model_dump(mode="json")


def store_study_document(db: Session, session_id: uuid.UUID, topic: str) -> None:
    """Give the session the document that a topic-button start used to store.

    The state is written directly, since the engine refuses to start on `study_scope`.
    """
    state = SessionState.model_validate_json(
        json.dumps(
            {
                "session_id": str(session_id),
                "branches": {
                    "main": {
                        "id": "main",
                        "parent_id": None,
                        "spawning_step_id": None,
                        "holder_id": None,
                        "blocking": True,
                        "step_ids": ["s1"],
                        "report": None,
                    }
                },
                "steps": {
                    "s1": {
                        "id": "s1",
                        "branch_id": "main",
                        "node_id": "study_scope",
                        "status": "active",
                        "wait": None,
                        "received": {
                            "via": "start",
                            "fields": {"topic": topic, "settled": None, "watches": []},
                            "note": None,
                        },
                        "events": [],
                        "reports": [],
                        "values": {},
                    }
                },
                "step_counter": 1,
            }
        )
    )
    row = db.get(AgentSession, session_id)
    assert row is not None
    row.graph_state = state.model_dump(mode="json")
    db.commit()


@pytest.fixture(autouse=True)
def tolerate_started_documents(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the creation paths accept the document the flush hook already started."""
    start = graph.start_document

    def start_unless_started(db: Session, session_id: uuid.UUID) -> str:
        hooked = event.contains(Session, "before_flush", _start_documents)
        row = db.get(AgentSession, session_id) if hooked else None
        if row is not None and row.graph_state is not None:
            return graph.current_step(db, session_id)
        return start(db, session_id)

    fork_document = graph.fork_document

    def fork_over_started(
        db: Session, source_id: uuid.UUID, step_id: str, session_id: uuid.UUID
    ) -> str:
        hooked = event.contains(Session, "before_flush", _start_documents)
        row = db.get(AgentSession, session_id) if hooked else None
        if row is not None and row.graph_state is not None:
            row.graph_state = None
            db.flush()
        return fork_document(db, source_id, step_id, session_id)

    monkeypatch.setattr(session_service, "start_document", start_unless_started)
    monkeypatch.setattr(fork, "fork_document", fork_over_started)


@pytest.fixture
def production_documents() -> Iterator[None]:
    """Turn the flush hook off for one test, which makes `start_document` strict.

    A created session then only gets the document its production path starts.
    """
    event.remove(Session, "before_flush", _start_documents)
    try:
        yield
    finally:
        event.listen(Session, "before_flush", _start_documents)
