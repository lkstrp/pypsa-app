"""The context graph's stores over the app database.

Both work inside the caller's transaction and never commit. The session document is
a JSON column on the session row, a step's thread is the session's message rows
tagged with that step.
"""

from __future__ import annotations

import json
import uuid
from typing import TYPE_CHECKING

from sqlalchemy import select

from contextgraph import SessionState
from pypsa_app.backend.models import AgentMessage, AgentSession

if TYPE_CHECKING:
    from collections.abc import Callable

    from pydantic import JsonValue
    from sqlalchemy.orm import Session


def _uuid(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


def _document(state: SessionState) -> dict[str, JsonValue]:
    return state.model_dump(mode="json")


def _state(document: dict[str, JsonValue]) -> SessionState:
    # Via JSON text, as the strict state models reject a list for a tuple.
    return SessionState.model_validate_json(json.dumps(document))


class DbSessionStore:
    """Keeps each session's document on its `agent_sessions` row.

    The row exists before its document does, so `create` fills the column. On
    Postgres `update` holds the row lock until the caller commits. On SQLite the
    caller takes `begin_write` first.
    """

    def __init__(self, db: Session) -> None:
        self._db = db

    def _row(self, session_id: str, *, lock: bool = False) -> AgentSession:
        row_id = _uuid(session_id)
        row = None
        if row_id is not None:
            query = select(AgentSession).where(AgentSession.id == row_id)
            if lock:
                query = query.with_for_update().execution_options(
                    populate_existing=True
                )
            row = self._db.scalars(query).one_or_none()
        if row is None:
            raise KeyError(session_id)
        return row

    def create(self, state: SessionState) -> None:
        row = self._row(state.session_id, lock=True)
        if row.graph_state is not None:
            msg = f"session {state.session_id!r} already exists"
            raise ValueError(msg)
        row.graph_state = _document(state)
        self._db.flush()

    def load(self, session_id: str) -> SessionState:
        row = self._row(session_id)
        if row.graph_state is None:
            raise KeyError(session_id)
        return _state(row.graph_state)

    def update[T](
        self,
        session_id: str,
        change: Callable[[SessionState], tuple[SessionState, T]],
    ) -> T:
        row = self._row(session_id, lock=True)
        if row.graph_state is None:
            raise KeyError(session_id)
        new_state, result = change(_state(row.graph_state))
        if new_state.session_id != session_id:
            msg = "a change cannot move a state to another session id"
            raise ValueError(msg)
        row.graph_state = _document(new_state)
        self._db.flush()
        return result


class MessageThreads:
    """A step's thread is the ids of its active message rows, oldest first."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def rows(self, session_id: str, step_id: str) -> list[AgentMessage]:
        """Return the step's active rows, oldest first."""
        row_id = _uuid(session_id)
        if row_id is None:
            return []
        return list(
            self._db.scalars(
                select(AgentMessage)
                .where(
                    AgentMessage.session_id == row_id,
                    AgentMessage.step_id == step_id,
                    AgentMessage.active.is_(True),
                )
                .order_by(AgentMessage.created_at)
            )
        )

    def thread(self, session_id: str, step_id: str) -> tuple[JsonValue, ...]:
        return tuple(str(row.id) for row in self.rows(session_id, step_id))

    def append(self, session_id: str, step_id: str, entry: JsonValue) -> None:
        """Move the session's row named by `entry["message_id"]` into the step."""
        owner = _uuid(session_id)
        message_id = (
            _uuid(str(entry["message_id"]))
            if isinstance(entry, dict) and "message_id" in entry
            else None
        )
        row = (
            self._db.scalars(
                select(AgentMessage).where(
                    AgentMessage.id == message_id, AgentMessage.session_id == owner
                )
            ).one_or_none()
            if owner is not None and message_id is not None
            else None
        )
        if row is None:
            msg = f"no message row {entry!r} in session {session_id!r}"
            raise KeyError(msg)
        row.step_id = step_id
        self._db.flush()
