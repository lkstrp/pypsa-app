"""The LLM meter, through the app's model over a scripted provider."""

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from decimal import Decimal

import httpx
import pytest
from pydantic_ai.exceptions import (
    ModelAPIError,
    ModelHTTPError,
    UnexpectedModelBehavior,
)
from pydantic_ai.messages import (
    InstructionPart,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    RetryPromptPart,
    SystemPromptPart,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.tools import ToolDefinition
from sqlalchemy.orm import Session

from pypsa_app.backend.models import Meter
from pypsa_app.backend.services.metering.entries import (
    current_usage_context,
    usage_context,
)
from pypsa_app.backend.services.metering.llm import MeteredModel
from tests.support.metering import (
    MeteredTurn,
    completion,
    held_insert,
    metered_model,
    warnings_of,
)
from tests.support.settings import settings_override
from tests.support.worlds import *  # noqa: F403

PRICES = {
    "m": {"input": 3, "output": 15, "cache_read": 0.3, "cache_write": 3.75},
}
USAGE = {
    "prompt_tokens": 1000,
    "completion_tokens": 100,
    "total_tokens": 1100,
    "prompt_tokens_details": {"cached_tokens": 400, "cache_write_tokens": 100},
}
NO_PARAMETERS = ModelRequestParameters()
# 401 characters, 101 estimated tokens. In bytes it is twice as long.
PROMPT: list[ModelMessage] = [ModelRequest(parts=[UserPromptPart("é" * 401)])]


def _event(delta: dict | None, usage: dict | None = None) -> bytes:
    choices = [{"index": 0, "delta": delta, "finish_reason": None}]
    chunk = {
        "id": "x",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "m",
        "choices": [] if delta is None else choices,
        "usage": usage,
    }
    return f"data: {json.dumps(chunk)}\n\n".encode()


DONE = b"data: [DONE]\n\n"

# 29 characters, 8 estimated tokens. Reasoning sent twice counts once.
REPLY = [
    _event({"content": "c" * 10}),
    _event({"reasoning": "r" * 8, "reasoning_content": "r" * 8}),
    _event(
        {
            "tool_calls": [
                {
                    "index": 0,
                    "id": "c0",
                    "type": "function",
                    "function": {"name": "run", "arguments": "t" * 7},
                },
                {
                    "index": 1,
                    "id": "c1",
                    "type": "function",
                    "function": {"name": "run", "arguments": "u" * 4},
                },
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

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for part in self.parts:
            yield part
        self.drained.set()
        if self.error is not None:
            raise self.error
        if self.hang:
            await asyncio.Event().wait()


def _streaming(body: _Parts | list[bytes]) -> MeteredModel:
    stream = body if isinstance(body, _Parts) else _Parts(body)
    headers = {"content-type": "text/event-stream"}
    return metered_model(lambda _: httpx.Response(200, headers=headers, stream=stream))


def _replying(body: dict, *, status: int = 200, name: str = "m") -> MeteredModel:
    return metered_model(lambda _: httpx.Response(status, json=body), name=name)


async def _stream(model: MeteredModel) -> None:
    async with model.request_stream(PROMPT, None, NO_PARAMETERS) as reply:
        async for _ in reply:
            pass


async def _request(model: MeteredModel) -> ModelResponse:
    return await model.request(PROMPT, None, NO_PARAMETERS)


@pytest.fixture
def turn(engine_db: Session) -> MeteredTurn:
    settings_override(billing={"llm_prices": PRICES})
    return MeteredTurn(engine_db)


def _assert_estimate(turn: MeteredTurn, caplog, *, output_tokens: int) -> None:
    (row,) = turn.rows()
    assert row.detail["estimated"] is True
    assert (row.detail["input_tokens"], row.detail["output_tokens"]) == (
        101,
        output_tokens,
    )
    assert row.detail["cache_read_tokens"] == 0
    assert row.detail["cache_write_tokens"] == 0
    assert row.quantity == Decimal(101 + output_tokens)
    assert row.amount == -(101 * 3 + output_tokens * 15)
    assert (row.source_kind, row.source_id) == ("message", str(turn.message.id))
    assert turn.columns() == (101, output_tokens, 0, 0)
    assert len(warnings_of(caplog)) == 1


async def test_a_plain_reply_writes_one_priced_row(
    turn: MeteredTurn, caplog: pytest.LogCaptureFixture
) -> None:
    with usage_context(turn.ctx):
        assert current_usage_context() == turn.ctx
        response = await _request(_replying(completion(usage=USAGE)))
    assert current_usage_context() is None

    assert response.text == "hi"
    (row,) = turn.rows()
    assert (row.meter, row.unit, row.resource) == (Meter.LLM, "token", "m")
    assert (row.source_kind, row.source_id) == ("message", str(turn.message.id))
    assert (row.user_id, row.project_id) == (turn.user.id, turn.project.id)
    assert row.quantity == Decimal(1100)
    # 500 uncached in, 100 out, 400 cache read, 100 cache write, per million tokens.
    assert row.amount == -(500 * 3 + 100 * 15 + 400 * 0.3 + 100 * 3.75)
    assert row.detail["input_tokens"] == 1000
    assert row.detail["cache_read_tokens"] == 400
    assert row.detail["cache_write_tokens"] == 100
    assert row.detail["output_tokens"] == 100
    assert Decimal(row.detail["unit_prices"]["cache_write"]) == Decimal("3.75")
    assert turn.columns() == (1000, 100, 400, 100)
    assert "estimated" not in row.detail
    assert warnings_of(caplog) == []


async def test_a_full_stream_writes_one_row_from_its_usage_chunk(
    turn: MeteredTurn, caplog: pytest.LogCaptureFixture
) -> None:
    with usage_context(turn.ctx):
        await _stream(_streaming([*REPLY, _event(None, USAGE), DONE]))

    (row,) = turn.rows()
    assert row.quantity == Decimal(1100)
    assert row.amount == -(500 * 3 + 100 * 15 + 400 * 0.3 + 100 * 3.75)
    assert turn.columns() == (1000, 100, 400, 100)
    assert warnings_of(caplog) == []


async def test_running_totals_in_several_chunks_book_the_last_one(
    turn: MeteredTurn,
) -> None:
    def total(output: int) -> dict:
        return {**USAGE, "completion_tokens": output, "total_tokens": 1000 + output}

    parts = [
        _event({"content": "a"}, total(10)),
        _event({"content": "b"}, total(60)),
        _event({"content": "c"}),
        _event(None, total(100)),
        DONE,
    ]
    with usage_context(turn.ctx):
        await _stream(_streaming(parts))

    assert len(turn.rows()) == 1
    assert turn.columns() == (1000, 100, 400, 100)


async def test_a_stream_closed_before_its_usage_chunk_is_estimated(
    turn: MeteredTurn, caplog: pytest.LogCaptureFixture
) -> None:
    model = _streaming([*REPLY, _event(None, USAGE), DONE])
    with usage_context(turn.ctx):
        async with model.request_stream(PROMPT, None, NO_PARAMETERS) as reply:
            async for _ in reply:
                if len(reply.get().tool_calls) == 2:
                    break

    _assert_estimate(turn, caplog, output_tokens=8)


async def _cancel_mid_stream(turn: MeteredTurn, stream: _Parts) -> None:
    with usage_context(turn.ctx):
        task = asyncio.create_task(_stream(_streaming(stream)))
    await stream.drained.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_a_stream_cancelled_in_the_middle_is_estimated(
    turn: MeteredTurn, caplog: pytest.LogCaptureFixture
) -> None:
    await _cancel_mid_stream(turn, _Parts(REPLY, hang=True))

    _assert_estimate(turn, caplog, output_tokens=8)


async def test_a_stream_cancelled_after_its_usage_chunk_keeps_its_numbers(
    turn: MeteredTurn, caplog: pytest.LogCaptureFixture
) -> None:
    await _cancel_mid_stream(turn, _Parts([*REPLY, _event(None, USAGE)], hang=True))

    (row,) = turn.rows()
    assert "estimated" not in row.detail
    assert turn.columns() == (1000, 100, 400, 100)
    assert warnings_of(caplog) == []


async def test_a_stream_that_breaks_in_the_middle_is_estimated(
    turn: MeteredTurn, caplog: pytest.LogCaptureFixture
) -> None:
    broken = _Parts(REPLY, error=httpx.ReadError("cut"))
    with usage_context(turn.ctx), pytest.raises(ModelAPIError):
        await _stream(_streaming(broken))

    _assert_estimate(turn, caplog, output_tokens=8)


async def test_a_failing_consumer_leaves_one_row(turn: MeteredTurn) -> None:
    model = _streaming([*REPLY, _event(None, USAGE), DONE])

    async def consume() -> None:
        async with model.request_stream(PROMPT, None, NO_PARAMETERS) as reply:
            async for _ in reply:
                pass
            raise RuntimeError("consumer failed")

    with usage_context(turn.ctx), pytest.raises(RuntimeError, match="consumer"):
        await consume()

    assert len(turn.rows()) == 1
    assert turn.columns() == (1000, 100, 400, 100)


@pytest.mark.parametrize(
    "usage",
    [None, {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}],
    ids=["missing", "zero"],
)
async def test_a_stream_ending_without_usable_usage_is_estimated(
    turn: MeteredTurn, caplog: pytest.LogCaptureFixture, usage: dict | None
) -> None:
    with usage_context(turn.ctx):
        await _stream(_streaming([*REPLY, _event(None, usage), DONE]))

    _assert_estimate(turn, caplog, output_tokens=8)


async def test_a_plain_reply_without_usage_is_estimated(
    turn: MeteredTurn, caplog: pytest.LogCaptureFixture
) -> None:
    function = {"name": "run", "arguments": "t" * 11}
    message = {
        "content": "c" * 10,
        "reasoning_content": "r" * 9,
        "reasoning": "r" * 9,
        "tool_calls": [{"id": "c0", "type": "function", "function": function}],
    }
    with usage_context(turn.ctx):
        await _request(_replying(completion(message)))

    # 10 + 9 + 11 = 30 characters.
    _assert_estimate(turn, caplog, output_tokens=8)


@pytest.mark.parametrize(
    "parts", [[], [b": keep-alive\n\n"]], ids=["headers", "keep-alive"]
)
async def test_a_stream_cancelled_before_its_first_chunk_books_only_what_was_sent(
    turn: MeteredTurn, caplog: pytest.LogCaptureFixture, parts: list[bytes]
) -> None:
    await _cancel_mid_stream(turn, _Parts(parts, hang=True))

    _assert_estimate(turn, caplog, output_tokens=0)


async def test_a_stream_that_breaks_before_its_first_chunk_books_only_what_was_sent(
    turn: MeteredTurn, caplog: pytest.LogCaptureFixture
) -> None:
    silent = _Parts([], error=httpx.ReadTimeout("silence"))
    with usage_context(turn.ctx), pytest.raises(ModelAPIError):
        await _stream(_streaming(silent))

    _assert_estimate(turn, caplog, output_tokens=0)


async def _cancel_before_the_answer(turn: MeteredTurn, call: Callable) -> None:
    sent = asyncio.Event()

    async def hang(_: httpx.Request) -> httpx.Response:
        sent.set()
        await asyncio.Event().wait()
        raise AssertionError

    with usage_context(turn.ctx):
        task = asyncio.create_task(call(metered_model(hang)))
    await sent.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_a_stream_cancelled_before_the_answer_writes_no_row_and_warns(
    turn: MeteredTurn, caplog: pytest.LogCaptureFixture
) -> None:
    await _cancel_before_the_answer(turn, _stream)

    assert turn.rows() == []
    assert len(warnings_of(caplog)) == 1


async def test_a_cancelled_plain_call_books_only_what_was_sent(
    turn: MeteredTurn, caplog: pytest.LogCaptureFixture
) -> None:
    await _cancel_before_the_answer(turn, _request)

    _assert_estimate(turn, caplog, output_tokens=0)


async def test_a_plain_reply_the_library_rejects_books_only_what_was_sent(
    turn: MeteredTurn, caplog: pytest.LogCaptureFixture
) -> None:
    body = completion(usage=USAGE)
    body["choices"][0]["finish_reason"] = "error"
    with usage_context(turn.ctx), pytest.raises(UnexpectedModelBehavior):
        await _request(_replying(body))

    _assert_estimate(turn, caplog, output_tokens=0)


@pytest.mark.parametrize(
    ("body", "error"),
    [
        pytest.param(b'{"id": "x", "cho', ModelAPIError, id="cut-off"),
        pytest.param(
            json.dumps({**completion(usage=USAGE), "choices": []}).encode(),
            IndexError,
            id="no-choices",
        ),
    ],
)
async def test_a_plain_reply_the_library_cannot_read_books_only_what_was_sent(
    turn: MeteredTurn,
    caplog: pytest.LogCaptureFixture,
    body: bytes,
    error: type[Exception],
) -> None:
    headers = {"content-type": "application/json"}
    model = metered_model(lambda _: httpx.Response(200, headers=headers, content=body))
    with usage_context(turn.ctx), pytest.raises(error):
        await _request(model)

    _assert_estimate(turn, caplog, output_tokens=0)


@pytest.mark.parametrize("call", [_request, _stream], ids=["plain", "stream"])
async def test_a_connection_that_breaks_before_the_reply_writes_no_row_and_warns(
    turn: MeteredTurn, caplog: pytest.LogCaptureFixture, call: Callable
) -> None:
    def broken(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    with usage_context(turn.ctx), pytest.raises(ModelAPIError):
        await call(metered_model(broken))

    assert turn.rows() == []
    assert len(warnings_of(caplog)) == 1


@pytest.mark.parametrize("call", [_request, _stream], ids=["plain", "stream"])
async def test_an_error_answer_writes_no_row(
    turn: MeteredTurn, caplog: pytest.LogCaptureFixture, call: Callable
) -> None:
    refusal = _replying({"error": {"message": "boom"}}, status=500)
    with usage_context(turn.ctx), pytest.raises(ModelHTTPError):
        await call(refusal)

    assert turn.rows() == []
    assert turn.columns() == (None, None, None, None)
    assert warnings_of(caplog) == []


async def test_a_second_cancel_during_the_write_keeps_the_row(
    turn: MeteredTurn, caplog: pytest.LogCaptureFixture
) -> None:
    stream = _Parts(REPLY, hang=True)
    with usage_context(turn.ctx):
        task = asyncio.create_task(_stream(_streaming(stream)))

    async with held_insert() as reached:
        await stream.drained.wait()
        task.cancel()
        await asyncio.wait_for(reached.wait(), 10)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    _assert_estimate(turn, caplog, output_tokens=8)


async def test_an_unknown_model_writes_a_zero_priced_row_and_warns_once(
    turn: MeteredTurn, caplog: pytest.LogCaptureFixture
) -> None:
    # The meter remembers warned names per process, so each database leg needs its own.
    name = f"unpriced-{turn.message.id}"
    model = _replying(completion(model=name, usage=USAGE), name=name)
    with usage_context(turn.ctx):
        await _request(model)
        await _request(model)

    row, _ = turn.rows()
    assert (row.resource, row.amount, row.unit_price) == (name, 0, 0)
    assert row.quantity == Decimal(1100)
    assert len(warnings_of(caplog)) == 1


async def test_the_requested_model_prices_a_reply_under_an_unknown_name(
    turn: MeteredTurn,
) -> None:
    with usage_context(turn.ctx):
        await _request(_replying(completion(model="m-2026", usage=USAGE)))

    (row,) = turn.rows()
    assert row.resource == "m-2026"
    assert row.amount == -(500 * 3 + 100 * 15 + 400 * 0.3 + 100 * 3.75)


@pytest.mark.parametrize("stream", [False, True], ids=["plain", "stream"])
async def test_a_call_without_a_context_writes_no_row_and_warns(
    turn: MeteredTurn, caplog: pytest.LogCaptureFixture, *, stream: bool
) -> None:
    if stream:
        await _stream(_streaming([*REPLY, _event(None, USAGE), DONE]))
    else:
        await _request(_replying(completion(usage=USAGE)))

    assert turn.rows() == []
    assert len(warnings_of(caplog)) == 1


async def test_the_message_columns_accumulate_over_requests(turn: MeteredTurn) -> None:
    with usage_context(turn.ctx):
        await _request(_replying(completion(usage=USAGE)))
        await _stream(_streaming([*REPLY, _event(None, USAGE), DONE]))

    assert len(turn.rows()) == 2
    assert turn.columns() == (2000, 200, 800, 200)


async def test_a_turn_that_fails_after_one_request_keeps_its_row(
    turn: MeteredTurn,
) -> None:
    async def failing_turn() -> None:
        with usage_context(turn.ctx):
            await _request(_replying(completion(usage=USAGE)))
            raise RuntimeError("turn failed")

    with pytest.raises(RuntimeError):
        await failing_turn()

    assert len(turn.rows()) == 1
    assert turn.columns() == (1000, 100, 400, 100)


async def _estimated_input(
    turn: MeteredTurn, messages: list[ModelMessage], parameters: ModelRequestParameters
) -> int:
    with usage_context(turn.ctx):
        await _replying(completion()).request(messages, None, parameters)
    (row,) = turn.rows()
    assert row.detail["estimated"] is True
    return row.detail["input_tokens"]


async def test_the_estimate_counts_every_text_of_the_history(
    turn: MeteredTurn,
) -> None:
    messages: list[ModelMessage] = [
        ModelRequest(
            parts=[SystemPromptPart("s" * 100), UserPromptPart(["u" * 60, "v" * 40])]
        ),
        ModelResponse(
            parts=[
                ThinkingPart("t" * 100),
                TextPart("a" * 100),
                # `{"k":"xx…"}`, 92 characters and the 8 around them.
                ToolCallPart("run", {"k": "x" * 92}, tool_call_id="c0"),
                ToolCallPart("run", '{"k":"' + "y" * 92 + '"}', tool_call_id="c1"),
            ]
        ),
        ModelRequest(
            parts=[
                ToolReturnPart("run", "r" * 100, tool_call_id="c0"),
                # The library adds "\n\nFix the errors and try again." to a retry.
                RetryPromptPart("e" * 69, tool_name="run", tool_call_id="c1"),
            ]
        ),
    ]

    # Eight texts of 100 characters.
    assert await _estimated_input(turn, messages, NO_PARAMETERS) == 200


@pytest.mark.parametrize("source", ["parameters", "history"])
async def test_the_estimate_counts_instructions_once(
    turn: MeteredTurn, source: str
) -> None:
    # Every request of a history repeats the instructions, the provider gets them once.
    text = "i" * 400
    messages: list[ModelMessage] = [
        ModelRequest(parts=[UserPromptPart("u" * 40)], instructions=text),
        ModelResponse(parts=[TextPart("a" * 40)]),
        ModelRequest(parts=[UserPromptPart("u" * 40)], instructions=text),
    ]
    parts = [InstructionPart(content="i" * 300), InstructionPart(content="i" * 100)]
    parameters = ModelRequestParameters(
        instruction_parts=parts if source == "parameters" else None
    )

    assert await _estimated_input(turn, messages, parameters) == 130


async def test_the_estimate_includes_the_tool_definitions(turn: MeteredTurn) -> None:
    schema = {"type": "object", "properties": {}}
    tool = ToolDefinition(
        name="n" * 10, description="d" * 53, parameters_json_schema=schema
    )
    messages: list[ModelMessage] = [ModelRequest(parts=[UserPromptPart("u" * 40)])]

    # 40 + 10 + 53 characters, and 33 of `{"type":"object","properties":{}}`.
    parameters = ModelRequestParameters(function_tools=[tool])
    assert await _estimated_input(turn, messages, parameters) == 34
