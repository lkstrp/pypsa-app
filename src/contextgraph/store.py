"""Where session state lives between engine calls."""

from __future__ import annotations

from typing import Protocol

from contextgraph.state import SessionState


class SessionStore(Protocol):
    """Keeps session states by id. It has no concurrency control.

    `load` and `save` raise `KeyError` for an unknown session id. `create` raises
    `ValueError` when the session id already exists. `load` should return a state
    detached from the stored one, and the engine copies the view it hands to
    conditions and tools, so an aliasing store does not let them change stored state.

    Moving a session between stores is stop, copy, resume. The source must take no
    writes once copied. The engine cannot enforce it, as a store has no owner.
    """

    def create(self, state: SessionState) -> None: ...

    def load(self, session_id: str) -> SessionState: ...

    def save(self, state: SessionState) -> None: ...


class InMemoryStore:
    """Keeps each state as JSON text, so every use exercises serialisation."""

    def __init__(self) -> None:
        self._texts: dict[str, str] = {}

    def create(self, state: SessionState) -> None:
        if state.session_id in self._texts:
            msg = f"session {state.session_id!r} already exists"
            raise ValueError(msg)
        self._texts[state.session_id] = state.model_dump_json()

    def load(self, session_id: str) -> SessionState:
        return SessionState.model_validate_json(self._texts[session_id])

    def save(self, state: SessionState) -> None:
        if state.session_id not in self._texts:
            raise KeyError(state.session_id)
        self._texts[state.session_id] = state.model_dump_json()
