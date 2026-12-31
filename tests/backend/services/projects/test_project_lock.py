"""The per-project workdir lock: exclusive, bounded, and free while waiting."""

from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.services.projects.publish import history_lock, workdir_lock
from tests.support.waiting import wait_for

if TYPE_CHECKING:
    from sqlalchemy import Engine

pytestmark = pytest.mark.usefixtures("db_engine")

PROJECT = uuid.UUID(int=1 << 96)
OTHER = uuid.UUID(int=2 << 96)


def test_a_held_lock_refuses_a_wait_of_zero_and_leaves_other_projects_free() -> None:
    with workdir_lock(PROJECT, wait=None):
        with (
            pytest.raises(UnavailableError, match="being prepared or published"),
            workdir_lock(PROJECT, wait=0),
        ):
            pytest.fail("two holders of one lock")
        with workdir_lock(OTHER, wait=0):
            pass
        with history_lock(PROJECT):
            pass


def test_a_failing_body_keeps_its_error_and_frees_the_lock() -> None:
    with pytest.raises(BlockingIOError, match="mine"), workdir_lock(PROJECT, wait=0):
        raise BlockingIOError("mine")

    with workdir_lock(PROJECT, wait=0):
        pass


@pytest.mark.parametrize("wait", [None, 30.0], ids=["unlimited", "limited"])
def test_a_waiter_gets_the_lock_once_the_holder_leaves(wait: float | None) -> None:
    got = threading.Event()

    def take() -> None:
        with workdir_lock(PROJECT, wait=wait):
            got.set()

    with ThreadPoolExecutor(1) as pool:
        with workdir_lock(PROJECT, wait=None):
            waiter = pool.submit(take)
            assert not got.wait(0.2)
        waiter.result(timeout=30)
    assert got.is_set()


def test_waiters_hold_no_connection_between_tries(db_engine: Engine) -> None:
    if db_engine.dialect.name != "postgresql":
        pytest.skip("only the Postgres lock lives on a connection")
    baseline = db_engine.pool.checkedout()
    tried = threading.Barrier(4)

    def take() -> None:
        tried.wait(timeout=30)
        with workdir_lock(PROJECT, wait=None):
            pass

    with ThreadPoolExecutor(3) as pool:
        with workdir_lock(PROJECT, wait=None):
            waiters = [pool.submit(take) for _ in range(3)]
            tried.wait(timeout=30)
            wait_for(
                lambda: db_engine.pool.checkedout() > baseline + 1 or None,
                timeout=10,
                interval=0.0005,
                message="no waiter ever tried the lock",
            )
            wait_for(
                lambda: db_engine.pool.checkedout() == baseline + 1 or None,
                timeout=10,
                interval=0.001,
                message="the waiters kept their connections",
            )
            assert not any(w.done() for w in waiters)
        for waiter in waiters:
            waiter.result(timeout=30)
    assert db_engine.pool.checkedout() == baseline
