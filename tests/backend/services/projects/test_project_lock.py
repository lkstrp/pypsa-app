"""The per-project locks: bounded, free while waiting, shared between tool calls."""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

import anyio
import pytest
from sqlalchemy import event

from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.services.projects.locks import (
    ToolCallRunningError,
    history_lock,
    tool_calls_held_off,
    workdir_lock,
    writing_tool_call,
)
from tests.support.waiting import wait_for

if TYPE_CHECKING:
    from collections.abc import Callable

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


def _free() -> bool:
    try:
        with tool_calls_held_off(PROJECT, wait=0):
            return True
    except ToolCallRunningError:
        return False


async def test_tool_calls_overlap_and_an_exclusive_holder_waits_for_both() -> None:
    got = threading.Event()

    def take() -> None:
        with tool_calls_held_off(PROJECT, wait=None):
            got.set()

    with ThreadPoolExecutor(1) as pool:
        async with writing_tool_call(PROJECT):
            async with writing_tool_call(PROJECT):
                assert not _free()
                with tool_calls_held_off(OTHER, wait=0), workdir_lock(PROJECT, wait=0):
                    pass
                waiter = pool.submit(take)
            assert not await asyncio.to_thread(got.wait, 0.3)
        await asyncio.to_thread(waiter.result, 30)
    assert got.is_set()


async def test_overlapping_tool_calls_of_a_project_share_one_connection(
    db_engine: Engine,
) -> None:
    if db_engine.dialect.name != "postgresql":
        pytest.skip("only the Postgres lock lives on a connection")
    baseline = db_engine.pool.checkedout()

    async with (
        contextlib.AsyncExitStack() as first,
        contextlib.AsyncExitStack() as later,
    ):
        await first.enter_async_context(writing_tool_call(PROJECT))
        for _ in range(3):
            await later.enter_async_context(writing_tool_call(PROJECT))
        await later.enter_async_context(writing_tool_call(OTHER))
        assert db_engine.pool.checkedout() == baseline + 2
        # The call that took the lock may end first.
        await first.aclose()
        assert not _free()
    assert _free()
    assert db_engine.pool.checkedout() == baseline


async def test_a_tool_call_waits_for_an_exclusive_holder() -> None:
    entered = asyncio.Event()

    async def call() -> None:
        async with writing_tool_call(PROJECT):
            entered.set()

    with tool_calls_held_off(PROJECT, wait=None):
        task = asyncio.create_task(call())
        await asyncio.wait([task], timeout=0.3)
        assert not entered.is_set()
    await asyncio.wait_for(task, 30)
    assert entered.is_set()


def _stall_shared_try(
    engine: Engine, monkeypatch: pytest.MonkeyPatch, *, release: bool
) -> tuple[threading.Event, threading.Event, Callable[[], None]]:
    """Hold the thread of a shared try or release just after it took effect."""
    reached, go = threading.Event(), threading.Event()

    def stall() -> None:
        if not go.is_set():
            reached.set()
            go.wait(timeout=30)

    if engine.dialect.name == "postgresql":
        wanted = (
            "pg_advisory_unlock_shared" if release else "pg_try_advisory_lock_shared"
        )

        def after(_conn, _cursor, statement, *_args) -> None:
            if wanted in statement:
                stall()

        event.listen(engine, "after_cursor_execute", after)
        return reached, go, lambda: event.remove(engine, "after_cursor_execute", after)

    flock = fcntl.flock
    wanted_op = fcntl.LOCK_UN if release else fcntl.LOCK_SH

    def stalling(handle, operation: int) -> None:
        flock(handle, operation)
        if operation & wanted_op:
            stall()

    monkeypatch.setattr(fcntl, "flock", stalling)
    return reached, go, lambda: None


@pytest.mark.parametrize("cancel", ["task", "scope"])
@pytest.mark.parametrize("during", ["acquire", "body", "release"])
async def test_a_cancelled_call_frees_the_lock(
    db_engine: Engine, monkeypatch: pytest.MonkeyPatch, during: str, cancel: str
) -> None:
    baseline = db_engine.pool.checkedout()
    inside = asyncio.Event()
    scope = anyio.CancelScope()

    async def call() -> None:
        with scope:
            async with writing_tool_call(PROJECT):
                inside.set()
                if during != "release":
                    await asyncio.Event().wait()

    def stop() -> None:
        if cancel == "task":
            task.cancel()
        else:
            scope.cancel()

    if during != "body":
        reached, go, undo = _stall_shared_try(
            db_engine, monkeypatch, release=during == "release"
        )
    task = asyncio.create_task(call())
    if during == "body":
        await asyncio.wait_for(inside.wait(), 30)
        stop()
    else:
        assert await asyncio.to_thread(reached.wait, 30)
        stop()
        await asyncio.wait([task], timeout=0.05)
        stop()
        await asyncio.wait([task], timeout=0.05)
        assert not task.done()
        go.set()
    await asyncio.wait([task], timeout=30)
    if during != "body":
        undo()

    assert task.done()
    assert task.cancelled() is (cancel == "task")
    # A scope's cancel is delivered at the body's first await.
    assert inside.is_set() is (during != "acquire" or cancel == "scope")
    assert _free()
    assert db_engine.pool.checkedout() == baseline
