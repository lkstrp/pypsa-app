"""The LLM meter, an HTTP transport hook that writes one ledger row per request."""

import asyncio
import gzip
import json
import logging
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.models import (
    AgentMessage,
    LedgerEntry,
    MessageStatus,
    Meter,
)
from pypsa_app.backend.services.metering.llm import (
    MeteringTransport,
    UsageContext,
    current_usage_context,
    usage_context,
)
from tests.support.agent_monitors import add_session
from tests.support.settings import settings_override
from tests.support.users import add_project, add_user
from tests.support.worlds import *  # noqa: F403

URL = "http://llm.test/v1/chat/completions"
PRICES = {
    "m": {"input": 3, "output": 15, "cache_read": 0.3, "cache_write": 3.75},
}
USAGE = {
    "prompt_tokens": 1000,
    "completion_tokens": 100,
    "total_tokens": 1100,
    "prompt_tokens_details": {"cached_tokens": 400, "cache_write_tokens": 100},
}


def _json_body(model: str = "m", usage: dict | None = USAGE) -> dict:
    body: dict = {"id": "x", "object": "chat.completion", "model": model, "choices": []}
    if usage is not None:
        body["usage"] = usage
    return body


def _sse(model: str = "m", usage: dict | None = USAGE) -> bytes:
    chunks = [
        {"model": model, "choices": [{"delta": {"content": "hi"}}], "usage": None},
        {"model": model, "choices": [], "usage": usage},
    ]
    lines = [f"data: {json.dumps(c)}\n\n" for c in chunks] + ["data: [DONE]\n\n"]
    return "".join(lines).encode()


class FakeInner(httpx.AsyncBaseTransport):
    def __init__(
        self,
        status: int = 200,
        *,
        body: dict | None = None,
        sse=None,
        gzip_sse: bool = False,
    ):
        self.gzip_sse = gzip_sse
        self.status = status
        self.body = body
        self.sse = sse
        self.requests: list[dict] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(json.loads(request.content))
        if self.sse is not None:
            headers = {"content-type": "text/event-stream"}
            data = self.sse
            if self.gzip_sse and "gzip" in request.headers.get("accept-encoding", ""):
                headers["content-encoding"] = "gzip"
                data = gzip.compress(data)
            return httpx.Response(self.status, headers=headers, stream=_Chunks(data))
        return httpx.Response(self.status, json=self.body)


class _Chunks(httpx.AsyncByteStream):
    def __init__(self, data: bytes) -> None:
        self.data = data

    async def __aiter__(self):
        # Split mid-line, as a network would.
        mid = len(self.data) // 2
        yield self.data[:mid]
        yield self.data[mid:]


class World:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.user = add_user(db)
        self.project = add_project(db, self.user)
        session = add_session(db, self.user, self.project)
        self.message = AgentMessage(
            session_id=session.id,
            role="assistant",
            parts={},
            status=MessageStatus.STREAMING,
        )
        db.add(self.message)
        db.commit()
        self.ctx = UsageContext(self.user.id, self.project.id, self.message.id)

    def rows(self) -> list[LedgerEntry]:
        self.db.expire_all()
        return list(self.db.scalars(select(LedgerEntry)))

    def columns(self) -> tuple[int | None, ...]:
        self.db.expire_all()
        m = self.db.get(AgentMessage, self.message.id)
        return (
            m.input_tokens,
            m.output_tokens,
            m.cache_read_tokens,
            m.cache_write_tokens,
        )


@pytest.fixture
def world(engine_db: Session) -> World:
    settings_override(billing={"llm_prices": PRICES})
    return World(engine_db)


async def _post(inner: FakeInner, *, stream: bool = False, model: str = "m"):
    async with httpx.AsyncClient(transport=MeteringTransport(inner)) as client:
        body = {"model": model, "messages": [], "stream": stream}
        response = await client.post(URL, json=body)
        await response.aread()
    return response


def _request(*, stream: bool) -> bytes:
    """A completion request of 401 characters, 101 estimated input tokens.

    The non-ASCII filler keeps its byte length apart from its character count.
    """
    head = f'{{"model":"m","stream":{json.dumps(stream)},"messages":["'
    return (head + "é" * (401 - len(head) - 3) + '"]}').encode()


def _event(delta: dict, usage: dict | None = None) -> bytes:
    chunk = {"model": "m", "choices": [{"delta": delta}], "usage": usage}
    return f"data: {json.dumps(chunk)}\n\n".encode()


# 29 characters, 8 estimated tokens. Reasoning sent twice counts once.
REPLY = [
    _event({"content": "c" * 10}),
    _event({"reasoning": "r" * 8, "reasoning_content": "r" * 8}),
    _event(
        {
            "tool_calls": [
                {"index": 0, "function": {"name": "run", "arguments": "t" * 7}},
                {"index": 1, "function": {"arguments": "u" * 4}},
            ]
        }
    ),
]


class _Parts(httpx.AsyncByteStream):
    """Yields each part, then hangs or raises as told."""

    def __init__(
        self,
        parts: list[bytes],
        *,
        hang: bool = False,
        error: Exception | None = None,
    ) -> None:
        self.parts = parts
        self.hang = hang
        self.error = error
        self.drained = asyncio.Event()
        self.closed = False

    async def __aiter__(self):
        for part in self.parts:
            yield part
        self.drained.set()
        if self.error is not None:
            raise self.error
        if self.hang:
            await asyncio.Event().wait()

    async def aclose(self) -> None:
        self.closed = True


class StreamInner(httpx.AsyncBaseTransport):
    def __init__(self, stream: _Parts) -> None:
        self.stream = stream
        self.headers: httpx.Headers | None = None

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.headers = request.headers
        return httpx.Response(200, stream=self.stream)


async def _send(inner: httpx.AsyncBaseTransport, *, stream: bool) -> None:
    async with httpx.AsyncClient(transport=MeteringTransport(inner)) as client:
        await client.post(URL, content=_request(stream=stream))


def _warnings(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.levelno >= logging.WARNING]


def _assert_estimate(world: World, caplog, *, output_tokens: int) -> None:
    (row,) = world.rows()
    assert row.detail["estimated"] is True
    assert (row.detail["input_tokens"], row.detail["output_tokens"]) == (
        101,
        output_tokens,
    )
    assert row.detail["cache_read_tokens"] == 0
    assert row.detail["cache_write_tokens"] == 0
    assert row.quantity == Decimal(101 + output_tokens)
    assert row.amount == -(101 * 3 + output_tokens * 15)
    assert (row.source_kind, row.source_id) == ("message", str(world.message.id))
    assert world.columns() == (101, output_tokens, 0, 0)
    assert len(_warnings(caplog)) == 1


async def test_a_stream_closed_before_its_usage_chunk_is_estimated(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    inner = StreamInner(_Parts([*REPLY, _event({}, USAGE)]))
    with usage_context(world.ctx):
        async with (
            httpx.AsyncClient(transport=MeteringTransport(inner)) as client,
            client.stream("POST", URL, content=_request(stream=True)) as response,
        ):
            chunks = response.aiter_raw()
            for _ in REPLY:
                await anext(chunks)

    _assert_estimate(world, caplog, output_tokens=8)


async def test_a_task_cancelled_mid_stream_is_estimated(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    stream = _Parts(REPLY, hang=True)

    async def consume() -> None:
        async with (
            httpx.AsyncClient(transport=MeteringTransport(StreamInner(stream))) as c,
            c.stream("POST", URL, content=_request(stream=True)) as response,
        ):
            async for _ in response.aiter_raw():
                pass

    with usage_context(world.ctx):
        task = asyncio.create_task(consume())
    await stream.drained.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    _assert_estimate(world, caplog, output_tokens=8)


@pytest.mark.parametrize(
    "usage",
    [
        None,
        "n/a",
        {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    ],
    ids=["missing", "not-an-object", "zero"],
)
async def test_a_stream_ending_without_usable_usage_is_estimated(
    world: World, caplog: pytest.LogCaptureFixture, usage
) -> None:
    parts = [*REPLY, _event({}, usage), b"data: [DONE]\n\n"]
    with usage_context(world.ctx):
        await _send(StreamInner(_Parts(parts)), stream=True)

    _assert_estimate(world, caplog, output_tokens=8)


async def test_a_non_stream_reply_without_usage_is_estimated(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    message = {
        "content": "c" * 10,
        "reasoning_content": "r" * 9,
        "reasoning": "r" * 4,
        "tool_calls": [{"function": {"name": "run", "arguments": "t" * 11}}],
    }
    body = json.dumps({"model": "m", "choices": [{"message": message}]}).encode()
    with usage_context(world.ctx):
        await _send(StreamInner(_Parts([body])), stream=False)

    # 10 + 9 + 11 = 30 characters.
    _assert_estimate(world, caplog, output_tokens=8)


@pytest.mark.parametrize(
    "error",
    [httpx.ReadError("cut"), asyncio.CancelledError()],
    ids=["read-error", "cancelled"],
)
async def test_a_cut_off_non_stream_body_is_estimated_and_reraised(
    world: World, caplog: pytest.LogCaptureFixture, error: BaseException
) -> None:
    stream = _Parts([b'{"choices":[{"mess', b'age":{"content":"ab'], error=error)
    inner = StreamInner(stream)
    with usage_context(world.ctx), pytest.raises(type(error)) as raised:
        await _send(inner, stream=False)

    assert raised.value is error
    assert stream.closed
    assert inner.headers["accept-encoding"] == "identity"
    # 37 received bytes.
    _assert_estimate(world, caplog, output_tokens=10)


@pytest.mark.parametrize(
    "error",
    [httpx.CloseError("close"), asyncio.CancelledError()],
    ids=["close-error", "cancelled"],
)
async def test_a_read_reply_whose_close_fails_keeps_its_exact_usage(
    world: World, caplog: pytest.LogCaptureFixture, error: BaseException
) -> None:
    class FailingClose(_Parts):
        async def aclose(self) -> None:
            raise error

    stream = FailingClose([json.dumps(_json_body()).encode()])
    with usage_context(world.ctx), pytest.raises(type(error)):
        await _send(StreamInner(stream), stream=False)

    (row,) = world.rows()
    assert row.quantity == USAGE["prompt_tokens"] + USAGE["completion_tokens"]
    assert "estimated" not in row.detail
    assert _warnings(caplog) == []


async def test_a_second_cancel_during_the_close_keeps_the_row(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    closing = asyncio.Event()

    class SlowClose(_Parts):
        async def aclose(self) -> None:
            closing.set()
            await asyncio.Event().wait()

    stream = SlowClose([b"x" * 33], hang=True)
    with usage_context(world.ctx):
        task = asyncio.create_task(_send(StreamInner(stream), stream=False))
        await stream.drained.wait()
        task.cancel()
        await closing.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    _assert_estimate(world, caplog, output_tokens=9)


async def test_a_non_stream_body_that_is_not_json_is_estimated(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    with usage_context(world.ctx):
        await _send(StreamInner(_Parts([b"x" * 33])), stream=False)

    _assert_estimate(world, caplog, output_tokens=9)


async def test_a_cancel_before_the_headers_writes_no_row_and_warns(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    class Cancelled(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request):
            raise asyncio.CancelledError

    with usage_context(world.ctx), pytest.raises(asyncio.CancelledError):
        await _send(Cancelled(), stream=True)

    assert world.rows() == []
    assert len(_warnings(caplog)) == 1


async def test_a_non_stream_request_writes_one_priced_row(world: World) -> None:
    with usage_context(world.ctx):
        assert current_usage_context() == world.ctx
        response = await _post(FakeInner(body=_json_body()))
    assert current_usage_context() is None

    assert response.json()["model"] == "m"
    (row,) = world.rows()
    assert (row.meter, row.unit, row.resource) == (Meter.LLM, "token", "m")
    assert row.source_kind == "message"
    assert row.source_id == str(world.message.id)
    assert row.user_id == world.user.id
    assert row.project_id == world.project.id
    assert row.quantity == Decimal(1100)
    # 500 uncached in, 100 out, 400 cache read, 100 cache write, per million tokens.
    assert row.amount == -(500 * 3 + 100 * 15 + 400 * 0.3 + 100 * 3.75)
    assert row.detail["input_tokens"] == 1000
    assert row.detail["cache_read_tokens"] == 400
    assert row.detail["cache_write_tokens"] == 100
    assert row.detail["output_tokens"] == 100
    assert Decimal(row.detail["unit_prices"]["cache_write"]) == Decimal("3.75")
    assert world.columns() == (1000, 100, 400, 100)
    assert "estimated" not in row.detail


@pytest.mark.parametrize("gzip_sse", [False, True], ids=["plain", "gzip"])
async def test_a_stream_request_writes_one_row_from_the_final_chunk(
    world: World, *, gzip_sse: bool
) -> None:
    inner = FakeInner(sse=_sse(), gzip_sse=gzip_sse)
    with usage_context(world.ctx):
        response = await _post(inner, stream=True)

    assert b"[DONE]" in response.content
    (row,) = world.rows()
    assert row.quantity == Decimal(1100)
    assert world.columns() == (1000, 100, 400, 100)
    assert inner.requests[0]["stream_options"]["include_usage"] is True


async def test_an_unknown_model_writes_a_zero_priced_row(world: World) -> None:
    with usage_context(world.ctx):
        await _post(FakeInner(body=_json_body("other")), model="other")

    (row,) = world.rows()
    assert (row.resource, row.amount, row.unit_price) == ("other", 0, 0)
    assert row.quantity == Decimal(1100)


async def test_an_http_error_writes_no_row(world: World) -> None:
    with usage_context(world.ctx):
        await _post(FakeInner(500, body={"error": "boom"}))

    assert world.rows() == []
    assert world.columns() == (None, None, None, None)


async def test_no_context_writes_no_row(world: World) -> None:
    assert current_usage_context() is None
    await _post(FakeInner(body=_json_body()))

    assert world.rows() == []


async def test_other_endpoints_are_not_metered(world: World) -> None:
    inner = FakeInner(body={"data": []})
    async with httpx.AsyncClient(transport=MeteringTransport(inner)) as client:
        with usage_context(world.ctx):
            await client.post("http://llm.test/v1/embeddings", json={"usage": USAGE})

    assert world.rows() == []


async def test_the_message_columns_accumulate_over_requests(world: World) -> None:
    with usage_context(world.ctx):
        await _post(FakeInner(body=_json_body()))
        await _post(FakeInner(sse=_sse()), stream=True)

    assert len(world.rows()) == 2
    assert world.columns() == (2000, 200, 800, 200)


async def test_a_turn_that_fails_after_one_request_keeps_its_row(
    world: World,
) -> None:
    async def failing_turn() -> None:
        with usage_context(world.ctx):
            await _post(FakeInner(body=_json_body()))
            raise RuntimeError("turn failed")

    with pytest.raises(RuntimeError):
        await failing_turn()

    assert len(world.rows()) == 1
    assert world.columns() == (1000, 100, 400, 100)
