"""`console.drain` against a fake backend tail."""

from __future__ import annotations

import pytest

from pypsa_app.backend.services.runs import console
from runner import TailResponse
from tests.support.fakes.console_tail import FakeTail, LargeTail
from tests.support.memory import peak_traced

MIB = 1024 * 1024


async def test_drain_stops_at_a_chunk_that_did_not_fill_its_limit() -> None:
    data = b"a" * (console.TAIL_LIMIT + 10)
    tail = FakeTail(data, exited=False)

    batch = await console.drain(tail, 0, max_chunks=16)

    assert batch == console.Batch(data.decode(), len(data), ended=False, more=False)
    assert tail.calls == [
        (0, console.TAIL_LIMIT),
        (console.TAIL_LIMIT, console.TAIL_LIMIT),
    ]


@pytest.mark.parametrize("exited", [False, True], ids=["running", "exited"])
async def test_drain_stops_after_max_chunks(*, exited: bool) -> None:
    tail = FakeTail(b"a" * (console.TAIL_LIMIT * 5), exited=exited)

    batch = await console.drain(tail, 0, max_chunks=3)

    assert len(tail.calls) == 3
    assert batch.next_offset == console.TAIL_LIMIT * 3
    assert (batch.ended, batch.more) == (False, True)


async def test_the_last_batch_of_an_exited_job_has_ended() -> None:
    data = b"a" * (console.TAIL_LIMIT * 2 + 1)
    tail = FakeTail(data, exited=True)

    batch = await console.drain(tail, 0, max_chunks=3)

    assert batch.next_offset == len(data)
    assert (batch.ended, batch.more) == (True, False)


async def test_a_filled_chunk_that_consumed_nothing_ends_the_drain() -> None:
    calls = 0

    async def tail(offset: int, limit: int) -> TailResponse:
        nonlocal calls
        calls += 1
        return TailResponse(
            stream="events",
            offset=offset,
            next_offset=offset,
            data="",
            exited=False,
            filled=True,
        )

    batch = await console.drain(tail, 0, max_chunks=16)

    assert calls == 1
    assert (batch.ended, batch.more) == (False, False)


async def test_an_oversized_chunk_counts_as_the_chunks_it_holds() -> None:
    size = console.TAIL_LIMIT * 16

    async def tail(offset: int, limit: int) -> TailResponse:
        return TailResponse(
            stream="events",
            offset=offset,
            next_offset=offset + size,
            data="x" * size,
            exited=True,
            filled=True,
        )

    batch = await console.drain(tail, 0, max_chunks=16)

    assert batch.next_offset == size
    assert batch.more is True


@pytest.mark.parametrize(
    "size",
    [
        pytest.param(100 * MIB, id="100mb"),
        pytest.param(2048 * MIB, id="2gb", marks=pytest.mark.slow),
    ],
)
async def test_draining_an_exited_tail_in_batches_stays_under_the_limit(
    size: int,
) -> None:
    tail = LargeTail(size)
    offset = 0
    with peak_traced() as peak:
        while True:
            batch = await console.drain(tail, offset, max_chunks=16)
            offset = batch.next_offset
            if not batch.more:
                break

    assert (offset, batch.ended) == (size, True)
    assert peak.bytes < 32 * MIB
