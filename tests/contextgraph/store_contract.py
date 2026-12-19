"""Contract tests every session store and thread store must pass.

A subclass provides a `store` or `threads` fixture, and a `seeded_step` fixture that
returns the `(session_id, step_id)` of a step the store being tested already knows.
A store that needs a session row first overrides the `sid` fixture, and one that
accepts only particular entries overrides the `entry_for` fixture.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from contextgraph import SessionState

if TYPE_CHECKING:
    from collections.abc import Callable

    from pydantic import JsonValue

    from contextgraph import SessionStore, ThreadStore


def _state(session_id: str = "a", counter: int = 0) -> SessionState:
    return SessionState(
        session_id=session_id,
        branches={},
        steps={},
        branch_counter=counter,
        step_counter=0,
    )


class SessionStoreContract:
    """Subclasses define a `store` fixture."""

    @pytest.fixture
    def sid(self) -> str:
        """The id the tests create and load under."""
        return "a"

    def test_create_then_load_round_trips(self, store: SessionStore, sid: str) -> None:
        store.create(_state(sid))
        assert store.load(sid) == _state(sid)

    def test_create_on_an_existing_id_raises(
        self, store: SessionStore, sid: str
    ) -> None:
        store.create(_state(sid))
        with pytest.raises(ValueError, match="already exists"):
            store.create(_state(sid))

    def test_load_unknown_raises(self, store: SessionStore) -> None:
        with pytest.raises(KeyError):
            store.load("nope")

    def test_update_unknown_raises(self, store: SessionStore) -> None:
        with pytest.raises(KeyError):
            store.update("nope", lambda state: (state, None))

    def test_update_saves_and_returns_the_result(
        self, store: SessionStore, sid: str
    ) -> None:
        store.create(_state(sid))

        def change(state: SessionState) -> tuple[SessionState, str]:
            return state.model_copy(update={"branch_counter": 7}), "done"

        assert store.update(sid, change) == "done"
        assert store.load(sid).branch_counter == 7

    def test_a_raising_change_leaves_the_state_untouched(
        self, store: SessionStore, sid: str
    ) -> None:
        store.create(_state(sid))

        def change(state: SessionState) -> tuple[SessionState, None]:
            _ = state.model_copy(update={"branch_counter": 9})
            msg = "boom"
            raise RuntimeError(msg)

        with pytest.raises(RuntimeError, match="boom"):
            store.update(sid, change)
        assert store.load(sid) == _state(sid)


class ThreadStoreContract:
    """Subclasses define `threads` and `seeded_step` fixtures."""

    @pytest.fixture
    def entry_for(self) -> Callable[[JsonValue], tuple[JsonValue, JsonValue]]:
        """Return a maker of `(entry to append, how the thread then lists it)`."""
        return lambda value: (value, value)

    def test_entries_keep_their_order(
        self,
        threads: ThreadStore,
        seeded_step: tuple[str, str],
        entry_for: Callable[[JsonValue], tuple[JsonValue, JsonValue]],
    ) -> None:
        session_id, step_id = seeded_step
        made = [entry_for("one"), entry_for({"two": 2}), entry_for("three")]
        for entry, _ in made:
            threads.append(session_id, step_id, entry)
        assert threads.thread(session_id, step_id) == tuple(seen for _, seen in made)

    def test_threads_are_per_session_and_step(
        self,
        threads: ThreadStore,
        seeded_step: tuple[str, str],
        entry_for: Callable[[JsonValue], tuple[JsonValue, JsonValue]],
    ) -> None:
        session_id, step_id = seeded_step
        threads.append(session_id, step_id, entry_for("mine")[0])
        assert threads.thread(session_id, step_id + "-other") == ()
        assert threads.thread(session_id + "-other", step_id) == ()

    def test_an_unknown_step_has_an_empty_thread(self, threads: ThreadStore) -> None:
        assert threads.thread("ghost", "s99") == ()
