"""The in-memory stores pass the contracts, and the engine writes through them."""

from __future__ import annotations

import threading

import pytest

from contextgraph import (
    Engine,
    InMemoryStore,
    InMemoryThreads,
    Refusal,
    Refused,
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

    def bump(state: SessionState) -> tuple[SessionState, None]:
        return state.model_copy(
            update={"branch_counter": state.branch_counter + 1}
        ), None

    def work() -> None:
        for _ in range(50):
            store.update("a", bump)

    workers = [threading.Thread(target=work) for _ in range(2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    assert store.load("a").branch_counter == 100


def test_append_on_a_closed_step_is_refused_and_leaves_the_thread(
    engine: Engine,
) -> None:
    session = engine.start("home")
    session.append("s1", "kept")
    session.take_next("s1", "home")
    with pytest.raises(Refused) as caught:
        session.append("s1", "late")
    assert caught.value.refusal is Refusal.STEP_CLOSED
    assert session.thread("s1") == ("kept",)
