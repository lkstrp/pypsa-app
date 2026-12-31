"""The LLM meter, a wrapper around the model.

It writes one ledger row per model call, and adds its tokens to the turn's message
row. A reply that reports no usage is estimated from its characters.
"""

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncGenerator, Iterable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import (
    BaseToolCallPart,
    BaseToolReturnPart,
    ModelMessage,
    ModelRequest,
    ModelRequestPart,
    ModelResponse,
    ModelResponsePart,
    RetryPromptPart,
    SystemPromptPart,
    TextContent,
    TextPart,
    ThinkingPart,
    UserPromptPart,
)
from pydantic_ai.models import ModelRequestParameters, StreamedResponse
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.settings import ModelSettings

from pypsa_app.backend.models import Meter
from pypsa_app.backend.services.metering import prices
from pypsa_app.backend.services.metering.entries import (
    TokenCounts,
    UsageContext,
    current_usage_context,
    write_entry,
)

logger = logging.getLogger(__name__)

_PRICE_SCALE = Decimal(1).scaleb(-9)
_CHARS_PER_TOKEN = 4
_warned_models: set[str] = set()
_answered: ContextVar[bool] = ContextVar("llm_call_answered", default=False)


def mark_answered() -> None:
    """Note that the provider answered the current call.

    The library can still fail on the answer, or wait for a stream's first chunk. A
    call that ends there is billed, one that breaks before the answer is not.
    """
    _answered.set(True)


def _prices_for(*models: str | None) -> dict[str, Decimal]:
    for name in models:
        if name and (price := prices.llm_price(name)) is not None:
            return prices.token_unit_prices(price)
    unpriced = next((m for m in models if m), "")
    if unpriced not in _warned_models:
        _warned_models.add(unpriced)
        logger.warning("No LLM price for model, metered at zero: %s", unpriced)
    return dict.fromkeys(("input", "output", "cache_read", "cache_write"), Decimal(0))


def _tokens(chars: int) -> int:
    return -(-chars // _CHARS_PER_TOKEN)


def _json_chars(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def _part_chars(part: ModelRequestPart | ModelResponsePart) -> int:
    """Characters of a part's text. Files count nothing."""
    match part:
        case UserPromptPart(content=content) if not isinstance(content, str):
            texts = (c.content if isinstance(c, TextContent) else c for c in content)
            return sum(len(text) for text in texts if isinstance(text, str))
        case UserPromptPart() | SystemPromptPart() | TextPart() | ThinkingPart():
            return len(part.content)
        case BaseToolReturnPart():
            return len(part.model_response_str())
        case RetryPromptPart():
            return len(part.model_response())
        case BaseToolCallPart(args=args) if args:
            # A cut-off stream leaves partial JSON, so a string is not parsed.
            return len(args) if isinstance(args, str) else _json_chars(args)
    return 0


def _parts_chars(parts: Iterable[ModelRequestPart | ModelResponsePart]) -> int:
    return sum(map(_part_chars, parts))


def _instruction_chars(
    messages: list[ModelMessage], parameters: ModelRequestParameters
) -> int:
    """Characters of the instructions, which the library sends once per call."""
    if parameters.instruction_parts is not None:
        return sum(len(part.content) for part in parameters.instruction_parts)
    requests = (m for m in reversed(messages) if isinstance(m, ModelRequest))
    last = next(requests, None)
    return len(last.instructions or "") if last else 0


@dataclass(frozen=True)
class _Call:
    """One metered model call."""

    ctx: UsageContext | None
    model: str
    messages: list[ModelMessage]
    parameters: ModelRequestParameters

    def _sent_chars(self) -> int:
        tools = self.parameters.tool_defs.values()
        return (
            sum(_parts_chars(message.parts) for message in self.messages)
            + _instruction_chars(self.messages, self.parameters)
            + sum(
                len(tool.name)
                + len(tool.description or "")
                + _json_chars(tool.parameters_json_schema)
                for tool in tools
            )
        )

    def _warn(self, message: str, *, exc_info: bool = False) -> None:
        logger.warning(
            message,
            extra={"message_id": str(self.ctx and self.ctx.message_id)},
            exc_info=exc_info,
        )

    def lost(self) -> None:
        """Log a call that ended before its reply, inside its `except` block."""
        self._warn("LLM call ended before its reply, not metered", exc_info=True)

    async def book(self, reply: ModelResponse | StreamedResponse | None) -> None:
        """Write the reply's usage, estimated where it reports none.

        Without a reply, only what was sent is estimated.
        """
        if self.ctx is None:
            self._warn("LLM call outside a usage context, not metered")
            return
        try:
            if isinstance(reply, StreamedResponse):
                reply = reply.get()
            await self._write(self.ctx, reply)
        except Exception:
            logger.exception(
                "Failed to meter an LLM call",
                extra={"message_id": str(self.ctx.message_id)},
            )

    async def _write(self, ctx: UsageContext, reply: ModelResponse | None) -> None:
        response_model = reply.model_name if reply else None
        estimated = reply is None or not (
            reply.usage.input_tokens + reply.usage.output_tokens
        )
        if reply is None or estimated:
            received = _parts_chars(reply.parts) if reply else 0
            counts = TokenCounts(_tokens(self._sent_chars()), _tokens(received), 0, 0)
            self._warn("LLM call without usable usage, tokens estimated")
        else:
            usage = reply.usage
            counts = TokenCounts(
                usage.input_tokens,
                usage.output_tokens,
                usage.cache_read_tokens,
                usage.cache_write_tokens,
            )
        quantity = Decimal(counts.input_tokens + counts.output_tokens)
        if quantity == 0:
            return
        unit_prices = _prices_for(response_model, self.model)
        cached = counts.cache_read_tokens + counts.cache_write_tokens
        amount = (
            max(counts.input_tokens - cached, 0) * unit_prices["input"]
            + counts.output_tokens * unit_prices["output"]
            + counts.cache_read_tokens * unit_prices["cache_read"]
            + counts.cache_write_tokens * unit_prices["cache_write"]
        )
        detail: dict[str, Any] = {
            **asdict(counts),
            "unit_prices": {k: str(v) for k, v in unit_prices.items()},
        }
        if estimated:
            detail["estimated"] = True
        await write_entry(
            ctx,
            meter=Meter.LLM,
            resource=response_model or self.model,
            unit="token",
            quantity=quantity,
            unit_price=(amount / quantity).quantize(_PRICE_SCALE),
            source_kind="message",
            source_id=str(ctx.message_id or uuid.uuid4()),
            detail=detail,
            message_tokens=counts,
        )


class MeteredModel(WrapperModel):
    """Books every call of the wrapped model on the current usage context.

    An error answer of the provider books nothing.
    """

    def _call(
        self, messages: list[ModelMessage], parameters: ModelRequestParameters
    ) -> _Call:
        return _Call(current_usage_context(), self.model_name, messages, parameters)

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        call = self._call(messages, model_request_parameters)
        _answered.set(False)
        try:
            response = await self.wrapped.request(
                messages, model_settings, model_request_parameters
            )
        except (Exception, asyncio.CancelledError) as e:
            # A cancel hides whether the provider had begun, an unreadable reply hides
            # its usage. Both count as sent.
            if _answered.get() or isinstance(e, asyncio.CancelledError):
                await call.book(None)
            elif not isinstance(e, ModelHTTPError):
                call.lost()
            raise
        await call.book(response)
        return response

    @asynccontextmanager
    async def request_stream(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
        run_context: RunContext[Any] | None = None,
    ) -> AsyncGenerator[StreamedResponse]:
        call = self._call(messages, model_request_parameters)
        stream: StreamedResponse | None = None
        _answered.set(False)
        try:
            async with self.wrapped.request_stream(
                messages, model_settings, model_request_parameters, run_context
            ) as stream:
                yield stream
        except (Exception, asyncio.CancelledError) as e:
            if stream is None:
                if _answered.get():
                    await call.book(None)
                elif not isinstance(e, ModelHTTPError):
                    call.lost()
            raise
        finally:
            # Outside the inner stream, so a failing close is booked too.
            if stream is not None:
                await call.book(stream)
