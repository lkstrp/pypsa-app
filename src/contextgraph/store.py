"""Where session state lives between engine calls."""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Protocol

from contextgraph.state import SessionState

if TYPE_CHECKING:
    from collections.abc import Callable


class SessionStore(Protocol):
    """Keeps session states by id.

    `update` loads the state, applies `change` and saves the result as one unit, so
    concurrent updates of a session do not lose each other, and returns the change's
    result. A change that raises leaves the stored state untouched. `load` and
    `update` raise `KeyError` for an unknown session id. `create` raises
    `ValueError` when the session id already exists. `load` should return a state
    detached from the stored one, and the engine copies the view it hands to
    conditions and tools, so an aliasing store does not let them change stored state.

    Moving a session between stores is stop, copy, resume. The source must take no
    writes once copied. The engine cannot enforce it, as a store has no owner.
    """

    def create(self, state: SessionState) -> None: ...

    def load(self, session_id: str) -> SessionState: ...

    def update[T](
        self,
        session_id: str,
        change: Callable[[SessionState], tuple[SessionState, T]],
    ) -> T: ...


class InMemoryStore:
    """Keeps each state as JSON text, so every use exercises serialisation."""

    def __init__(self) -> None:
        self._texts: dict[str, str] = {}
        self._lock = threading.Lock()

    def create(self, state: SessionState) -> None:
        with self._lock:
            if state.session_id in self._texts:
                msg = f"session {state.session_id!r} already exists"
                raise ValueError(msg)
            self._texts[state.session_id] = state.model_dump_json()

    def load(self, session_id: str) -> SessionState:
        with self._lock:
            text = self._texts[session_id]
        return SessionState.model_validate_json(text)

    def update[T](
        self,
        session_id: str,
        change: Callable[[SessionState], tuple[SessionState, T]],
    ) -> T:
        with self._lock:
            state = SessionState.model_validate_json(self._texts[session_id])
            new_state, result = change(state)
            if new_state.session_id != session_id:
                msg = "a change cannot move a state to another session id"
                raise ValueError(msg)
            self._texts[session_id] = new_state.model_dump_json()
        return result
