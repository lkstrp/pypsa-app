"""The write of one usage entry, shared by the LLM meter and the exec-call meter."""

import asyncio
import contextlib
import logging
import uuid
from collections.abc import Generator
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import func, update
from sqlalchemy.orm import Session

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import AgentMessage, Meter
from pypsa_app.backend.services.metering.ledger import record_usage

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class UsageContext:
    """Who a metered call is for. The message is the turn's assistant row."""

    user_id: uuid.UUID
    project_id: uuid.UUID | None
    message_id: uuid.UUID | None


_context: ContextVar[UsageContext | None] = ContextVar("usage_context", default=None)


@contextlib.contextmanager
def usage_context(ctx: UsageContext) -> Generator[None]:
    token = _context.set(ctx)
    try:
        yield
    finally:
        _context.reset(token)


def current_usage_context() -> UsageContext | None:
    return _context.get()


@dataclass(frozen=True)
class TokenCounts:
    """The tokens of one model call. The input includes the cached tokens."""

    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int


async def write_entry(  # noqa: PLR0913
    ctx: UsageContext,
    *,
    meter: Meter,
    resource: str,
    unit: str,
    quantity: Decimal,
    unit_price: Decimal,
    source_kind: str,
    source_id: str,
    detail: dict[str, Any] | None = None,
    message_tokens: TokenCounts | None = None,
) -> None:
    """Write a usage row and add `message_tokens` to the context's message row.

    A failed write is logged, never raised. A cancel of the caller does not stop
    the write.
    """

    def write() -> None:
        with new_session() as db:
            record_usage(
                db,
                user_id=ctx.user_id,
                project_id=ctx.project_id,
                meter=meter,
                resource=resource,
                unit=unit,
                quantity=quantity,
                unit_price=unit_price,
                source_kind=source_kind,
                source_id=source_id,
                detail=detail,
            )
            if ctx.message_id is not None and message_tokens is not None:
                _add_tokens(db, ctx.message_id, message_tokens)
            db.commit()

    async def write_logged() -> None:
        try:
            await asyncio.to_thread(write)
        except Exception:
            logger.exception(
                "Failed to write usage",
                extra={"source_kind": source_kind, "source_id": source_id},
            )

    # The error handling is shielded too, so a failure after a cancel is logged.
    await asyncio.shield(write_logged())


def _add_tokens(db: Session, message_id: uuid.UUID, tokens: TokenCounts) -> None:
    db.execute(
        update(AgentMessage)
        .where(AgentMessage.id == message_id)
        .values(
            {
                column: func.coalesce(getattr(AgentMessage, column), 0) + count
                for column, count in asdict(tokens).items()
            }
        )
    )
