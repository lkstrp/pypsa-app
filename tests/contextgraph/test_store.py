"""The in-memory stores pass the contracts."""

from __future__ import annotations

import threading

import pytest

from contextgraph import (
    InMemoryStore,
    InMemoryThreads,
    SessionState,
    SessionStore,
    ThreadStore,
)
from tests.contextgraph.store_contract import SessionStoreContract, ThreadStoreContract


class TestInMemoryStore(SessionStoreContract):
    @pytest.fixture
    def store(self) -> SessionStore:
        return InMemoryStore()


class TestInMemoryThreads(ThreadStoreContract):
    @pytest.fixture
    def threads(self) -> ThreadStore:
        return InMemoryThreads()

    @pytest.fixture
    def seeded_step(self) -> tuple[str, str]:
        return ("s", "s1")


def test_concurrent_updates_lose_none() -> None:
    store = InMemoryStore()
    store.create(
        SessionState(
            session_id="a", branches={}, steps={}, branch_counter=0, step_counter=0
        )
    )

    inside, overtaken = threading.Event(), threading.Event()

    def bump(state: SessionState) -> tuple[SessionState, None]:
        return state.model_copy(
            update={"branch_counter": state.branch_counter + 1}
        ), None

    def slow_bump(state: SessionState) -> tuple[SessionState, None]:
        inside.set()
        overtaken.wait(0.1)  # only a store without a lock lets the other one by
        return bump(state)

    def other() -> None:
        inside.wait(5)
        store.update("a", bump)
        overtaken.set()

    thread = threading.Thread(target=other)
    thread.start()
    store.update("a", slow_bump)
    thread.join()
    assert store.load("a").branch_counter == 2
