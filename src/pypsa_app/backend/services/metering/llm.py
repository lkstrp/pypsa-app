"""The LLM meter, an HTTP transport under the model.

It writes one ledger row per chat completion request, and adds its tokens to the
turn's message row. A reply that reports no usage is estimated from its characters.
"""

import asyncio
import contextlib
import json
import logging
import uuid
from collections.abc import AsyncIterator, Generator
from contextvars import ContextVar
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, cast

import httpx
from pydantic_ai.usage import RequestUsage
from sqlalchemy import func, update

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import AgentMessage, Meter
from pypsa_app.backend.services.metering import prices
from pypsa_app.backend.services.metering.ledger import record_usage

logger = logging.getLogger(__name__)

_PRICE_SCALE = Decimal(1).scaleb(-9)
_CHARS_PER_TOKEN = 4
_warned_models: set[str] = set()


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
class _Counts:
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int


def _counts(usage: dict[str, Any], model: str, request: httpx.Request) -> _Counts:
    """Token counts with pydantic-ai semantics, input includes cached tokens."""
    data = {k: v for k, v in usage.items() if v is not None}
    extracted = RequestUsage.extract(
        {"model": model, "usage": data},
        provider="openai",
        provider_url=f"{request.url.scheme}://{request.url.netloc.decode()}",
        provider_fallback="openai",
        api_flavor="chat",
    )
    details = data.get("prompt_tokens_details")
    if isinstance(details, dict) and isinstance(details.get("cache_write_tokens"), int):
        extracted.cache_write_tokens = details["cache_write_tokens"]
    return _Counts(
        extracted.input_tokens,
        extracted.output_tokens,
        extracted.cache_read_tokens,
        extracted.cache_write_tokens,
    )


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


def _length(value: Any) -> int:
    return len(value) if isinstance(value, str) else 0


def _reply_chars(data: dict[str, Any], key: str) -> int:
    """Characters the model wrote, in `choices[].delta` or `choices[].message`."""
    total = 0
    choices = data.get("choices")
    for choice in choices if isinstance(choices, list) else []:
        part = choice.get(key) if isinstance(choice, dict) else None
        if not isinstance(part, dict):
            continue
        total += _length(part.get("content"))
        # Some providers send the same reasoning under both names.
        total += max(
            _length(part.get("reasoning")), _length(part.get("reasoning_content"))
        )
        calls = part.get("tool_calls")
        for call in calls if isinstance(calls, list) else []:
            function = call.get("function") if isinstance(call, dict) else None
            if isinstance(function, dict):
                total += _length(function.get("arguments"))
    return total


def _write(
    ctx: UsageContext,
    counts: _Counts,
    response_model: str | None,
    request_model: str,
    *,
    estimated: bool,
) -> None:
    unit_prices = _prices_for(response_model, request_model)
    uncached = max(
        counts.input_tokens - counts.cache_read_tokens - counts.cache_write_tokens, 0
    )
    amount = (
        uncached * unit_prices["input"]
        + counts.output_tokens * unit_prices["output"]
        + counts.cache_read_tokens * unit_prices["cache_read"]
        + counts.cache_write_tokens * unit_prices["cache_write"]
    )
    quantity = Decimal(counts.input_tokens + counts.output_tokens)
    if quantity == 0:
        return
    blended = (amount / quantity).quantize(_PRICE_SCALE)
    detail: dict[str, Any] = {
        "input_tokens": counts.input_tokens,
        "output_tokens": counts.output_tokens,
        "cache_read_tokens": counts.cache_read_tokens,
        "cache_write_tokens": counts.cache_write_tokens,
        "unit_prices": {k: str(v) for k, v in unit_prices.items()},
    }
    if estimated:
        detail["estimated"] = True
    with new_session() as db:
        record_usage(
            db,
            user_id=ctx.user_id,
            project_id=ctx.project_id,
            meter=Meter.LLM,
            resource=response_model or request_model,
            unit="token",
            quantity=quantity,
            unit_price=blended,
            source_kind="message",
            source_id=str(ctx.message_id or uuid.uuid4()),
            detail=detail,
        )
        if ctx.message_id is not None:
            db.execute(
                update(AgentMessage)
                .where(AgentMessage.id == ctx.message_id)
                .values(
                    input_tokens=func.coalesce(AgentMessage.input_tokens, 0)
                    + counts.input_tokens,
                    output_tokens=func.coalesce(AgentMessage.output_tokens, 0)
                    + counts.output_tokens,
                    cache_read_tokens=func.coalesce(AgentMessage.cache_read_tokens, 0)
                    + counts.cache_read_tokens,
                    cache_write_tokens=func.coalesce(AgentMessage.cache_write_tokens, 0)
                    + counts.cache_write_tokens,
                )
            )
        db.commit()


@dataclass(frozen=True)
class _Call:
    """One metered request. `input_chars` counts the body as the caller sent it."""

    ctx: UsageContext | None
    request: httpx.Request
    model: str
    input_chars: int


async def _record(
    call: _Call, response_model: str | None, usage: Any, output_chars: int
) -> None:
    """Write the reply's usage, estimated where the provider reports none."""
    if call.ctx is None:
        logger.warning("LLM call outside a usage context, not metered")
        return
    try:
        counts, unreadable = None, None
        if isinstance(usage, dict):
            try:
                counts = _counts(usage, response_model or call.model, call.request)
            except Exception as exc:  # noqa: BLE001 - logged with the estimate below
                unreadable = exc
        estimated = counts is None or counts.input_tokens + counts.output_tokens == 0
        if estimated:
            counts = _Counts(_tokens(call.input_chars), _tokens(output_chars), 0, 0)
            logger.warning(
                "LLM reply without usable usage, tokens estimated",
                extra={"message_id": str(call.ctx.message_id)},
                exc_info=unreadable,
            )
        # Shielded, so a turn cancelled after the final chunk still lands its row.
        await asyncio.shield(
            asyncio.to_thread(
                _write,
                call.ctx,
                counts,
                response_model,
                call.model,
                estimated=estimated,
            )
        )
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("Failed to write LLM usage")


class _TeeStream(httpx.AsyncByteStream):
    """Passes the SSE bytes through, keeps the last `usage` and the model.

    Of the reply itself it keeps only the character count.
    """

    def __init__(self, inner: httpx.AsyncByteStream, call: _Call) -> None:
        self._inner = inner
        self._call = call
        self._chars = 0
        self._buffer = b""
        self._usage: Any = None
        self._model: str | None = None
        self._recorded = False

    def _feed(self, chunk: bytes) -> None:
        self._buffer += chunk
        *lines, self._buffer = self._buffer.split(b"\n")
        for line in lines:
            self._line(line.strip())

    def _line(self, line: bytes) -> None:
        if not line.startswith(b"data:"):
            return
        payload = line[5:].strip()
        if not payload or payload == b"[DONE]":
            return
        try:
            data = json.loads(payload)
        except ValueError:
            return
        if not isinstance(data, dict):
            return
        if isinstance(data.get("model"), str):
            self._model = data["model"]
        if isinstance(data.get("usage"), dict):
            self._usage = data["usage"]
        self._chars += _reply_chars(data, "delta")

    async def __aiter__(self) -> AsyncIterator[bytes]:
        async for chunk in self._inner:
            self._feed(chunk)
            yield chunk

    async def aclose(self) -> None:
        try:
            await self._inner.aclose()
        finally:
            if not self._recorded:
                self._recorded = True
                self._line(self._buffer.strip())
                await _record(self._call, self._model, self._usage, self._chars)


def _is_completion(request: httpx.Request) -> bool:
    return request.method == "POST" and request.url.path.endswith("/chat/completions")


def _with_usage_option(request: httpx.Request, body: dict[str, Any]) -> httpx.Request:
    options = body.get("stream_options")
    if isinstance(options, dict) and "include_usage" in options:
        return request
    body = {**body, "stream_options": {**(options or {}), "include_usage": True}}
    headers = {k: v for k, v in request.headers.items() if k != "content-length"}
    return httpx.Request(
        request.method,
        request.url,
        headers=headers,
        content=json.dumps(body).encode(),
        extensions=request.extensions,
    )


async def _read(stream: httpx.AsyncByteStream, call: _Call) -> bytes:
    """Read a whole reply, which the caller closes and meters.

    A cut-off one is closed and metered here, on the bytes that arrived.
    """
    received = bytearray()
    try:
        async for chunk in stream:
            received += chunk
    except (Exception, asyncio.CancelledError):
        try:
            await stream.aclose()
        except Exception:
            logger.warning(
                "Failed to close a cut-off LLM reply",
                extra={"message_id": str(call.ctx and call.ctx.message_id)},
                exc_info=True,
            )
        finally:
            # A second cancel can end the close, the row is still due.
            await _record(call, None, None, len(received))
        raise
    return bytes(received)


async def _record_reply(call: _Call, response: httpx.Response, raw: bytes) -> None:
    """Meter a whole reply, on its size when it is not a JSON object."""
    data = None
    with contextlib.suppress(ValueError):
        data = httpx.Response(
            response.status_code, headers=response.headers, content=raw
        ).json()
    if not isinstance(data, dict):
        await _record(call, None, None, len(raw))
        return
    model = data.get("model")
    await _record(
        call,
        model if isinstance(model, str) else None,
        data.get("usage"),
        _reply_chars(data, "message"),
    )


class MeteringTransport(httpx.AsyncBaseTransport):
    """Meters `POST .../chat/completions` and passes everything else through."""

    def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
        self._inner = inner

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if not _is_completion(request):
            return await self._inner.handle_async_request(request)
        try:
            body = json.loads(request.content)
        except (ValueError, httpx.RequestNotRead):
            return await self._inner.handle_async_request(request)
        if not isinstance(body, dict):
            return await self._inner.handle_async_request(request)
        streaming = body.get("stream") is True
        input_chars = len(request.content.decode(errors="replace"))
        if streaming:
            request = _with_usage_option(request, body)
        # The meter reads the wire bytes, so they must not be compressed.
        request.headers["accept-encoding"] = "identity"
        call = _Call(
            current_usage_context(),
            request,
            str(body.get("model", "")),
            input_chars,
        )
        try:
            response = await self._inner.handle_async_request(request)
        except asyncio.CancelledError:
            logger.warning("LLM call cancelled before its reply, not metered")
            raise
        if not response.is_success:
            return response
        # An async transport hands back an async stream.
        stream = cast("httpx.AsyncByteStream", response.stream)
        if streaming:
            return httpx.Response(
                response.status_code,
                headers=response.headers,
                stream=_TeeStream(stream, call),
                extensions=response.extensions,
            )
        raw = await _read(stream, call)
        try:
            await stream.aclose()
        finally:
            # A failed or cancelled close leaves the reply's row still due.
            await _record_reply(call, response, raw)
        return httpx.Response(
            response.status_code,
            headers=response.headers,
            content=raw,
            extensions=response.extensions,
        )
