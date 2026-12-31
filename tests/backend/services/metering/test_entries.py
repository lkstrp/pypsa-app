"""The one ledger write both meters end in."""

import asyncio
import uuid
from dataclasses import replace
from decimal import Decimal

import pytest
from sqlalchemy.orm import Session

from pypsa_app.backend.models import Meter
from pypsa_app.backend.services.metering.entries import (
    TokenCounts,
    UsageContext,
    write_entry,
)
from tests.support.metering import MeteredTurn, held_insert, warnings_of
from tests.support.worlds import *  # noqa: F403


@pytest.fixture
def turn(engine_db: Session) -> MeteredTurn:
    return MeteredTurn(engine_db)


async def _write(ctx: UsageContext, tokens: TokenCounts | None = None) -> None:
    await write_entry(
        ctx,
        meter=Meter.LLM,
        resource="m",
        unit="token",
        quantity=Decimal(30),
        unit_price=Decimal(2),
        source_kind="message",
        source_id="s1",
        detail={"k": "v"},
        message_tokens=tokens,
    )


async def test_an_entry_with_message_tokens_lands_on_both_rows(
    turn: MeteredTurn,
) -> None:
    await _write(turn.ctx, TokenCounts(20, 10, 5, 3))
    await _write(turn.ctx, TokenCounts(1, 2, 3, 4))

    row, _ = turn.rows()
    assert (row.user_id, row.project_id) == (turn.user.id, turn.project.id)
    assert (row.meter, row.resource, row.unit) == (Meter.LLM, "m", "token")
    assert (row.quantity, row.unit_price, row.amount) == (30, 2, -60)
    assert (row.source_kind, row.source_id) == ("message", "s1")
    assert row.detail == {"k": "v"}
    assert turn.columns() == (21, 12, 8, 7)


@pytest.mark.parametrize("missing", ["message", "tokens"])
async def test_an_entry_without_a_message_or_tokens_writes_only_the_ledger(
    turn: MeteredTurn, missing: str
) -> None:
    if missing == "message":
        await _write(replace(turn.ctx, message_id=None), TokenCounts(20, 10, 5, 3))
    else:
        await _write(turn.ctx)

    assert len(turn.rows()) == 1
    assert turn.columns() == (None, None, None, None)


async def test_a_failed_write_is_logged_and_does_not_raise(
    turn: MeteredTurn, caplog: pytest.LogCaptureFixture
) -> None:
    await _write(replace(turn.ctx, user_id=uuid.uuid4()), TokenCounts(20, 10, 5, 3))

    assert turn.rows() == []
    assert turn.columns() == (None, None, None, None)
    (record,) = warnings_of(caplog)
    assert record.exc_info
    assert (record.source_kind, record.source_id) == ("message", "s1")


async def _cancel_during_the_insert(ctx: UsageContext) -> None:
    """Cancel a write while its insert is held back, then let it go on."""
    async with held_insert() as reached:
        task = asyncio.create_task(_write(ctx, TokenCounts(20, 10, 5, 3)))
        await asyncio.wait_for(reached.wait(), 10)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


async def test_a_cancel_during_the_write_keeps_the_row(turn: MeteredTurn) -> None:
    await _cancel_during_the_insert(turn.ctx)

    assert len(turn.rows()) == 1
    assert turn.columns() == (20, 10, 5, 3)


async def test_a_write_that_fails_after_a_cancel_is_still_logged(
    turn: MeteredTurn, caplog: pytest.LogCaptureFixture
) -> None:
    await _cancel_during_the_insert(replace(turn.ctx, user_id=uuid.uuid4()))

    assert turn.rows() == []
    (record,) = warnings_of(caplog)
    assert record.source_id == "s1"
