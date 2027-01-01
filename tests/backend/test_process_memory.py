"""A finished test leaves neither its engine nor its event loop in memory."""

import asyncio
import gc
import weakref
from collections.abc import Iterator
from typing import Any

import anyio
import pytest
from sqlalchemy.orm import Session


@pytest.fixture(scope="module")
def finished() -> Iterator[list[weakref.ref[Any]]]:
    """Objects of this module's tests, all dead once the last test is torn down.

    Module scope, so the check runs after the function-scoped autouse fixtures.
    """
    refs: list[weakref.ref[Any]] = []
    yield refs
    gc.collect()
    survivors = [obj for ref in refs if (obj := ref()) is not None]
    assert survivors == []


def test_engine_is_released_after_its_test(
    engine_db: Session,
    finished: list[weakref.ref[Any]],
    request: pytest.FixtureRequest,
) -> None:
    # pytest keeps the last test's fixture values past the module teardown.
    request.node.funcargs.clear()
    # The seeded admin's flush has filled the mapper's statement cache by now.
    finished.append(weakref.ref(engine_db.get_bind().dialect))


def test_event_loop_is_released_after_its_test(
    finished: list[weakref.ref[Any]],
) -> None:
    async def use_worker_thread() -> None:
        finished.append(weakref.ref(asyncio.get_running_loop()))
        await anyio.to_thread.run_sync(lambda: None)

    asyncio.run(use_worker_thread())
