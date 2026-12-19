"""`console.drain` against a fake backend tail."""

from __future__ import annotations

from pypsa_app.backend.services.runs import console
from tests.support.fakes.console_tail import FakeTail


async def test_drain_stops_at_a_short_chunk() -> None:
    data = b"a" * (console.TAIL_LIMIT + 10)
    tail = FakeTail(data, exited=False)

    text, offset, ended = await console.drain(tail, 0, live_chunks=None)

    assert text == data.decode()
    assert offset == len(data)
    assert ended is False  # the job has not exited
    assert tail.calls == [
        (0, console.TAIL_LIMIT),
        (console.TAIL_LIMIT, console.TAIL_LIMIT),
    ]


async def test_drain_stops_at_live_chunks_while_not_exited() -> None:
    data = b"a" * (console.TAIL_LIMIT * 10)
    tail = FakeTail(data, exited=False)

    _, offset, ended = await console.drain(tail, 0, live_chunks=3)

    assert len(tail.calls) == 3
    assert offset == console.TAIL_LIMIT * 3
    assert ended is False


async def test_drain_of_an_exited_job_ignores_live_chunks() -> None:
    data = b"a" * (console.TAIL_LIMIT * 5 + 1)
    tail = FakeTail(data, exited=True)

    _, offset, ended = await console.drain(tail, 0, live_chunks=2)

    assert offset == len(data)
    assert len(tail.calls) == 6
    assert ended is True
