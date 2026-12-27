"""Build real OTLP/HTTP trace payloads for receiver tests.

Runs an actual ``pydantic_ai.Agent`` on a ``FunctionModel`` under a fresh
``TracerProvider``, so the spans exercised here are the same shape the real
app emits: one ``turn`` span (the receiver's ingest contract in ``store/spans.py``)
wrapping the pydantic-ai instrumentation spans for one tool-calling round trip.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import httpx
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic_ai import Agent
from pydantic_ai.agent import InstrumentationSettings
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from console.store.spans import (
    ATTR_MESSAGE_ID,
    ATTR_SESSION_ID,
    TURN_SPAN_NAME,
    SpanRecord,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from opentelemetry.sdk.trace import ReadableSpan
    from pydantic_ai.messages import ModelMessage

_TRACER_NAME = "pypsa_app.agent"


def _model_fn(
    tool_name: str, reply: str
) -> Callable[[list[ModelMessage], AgentInfo], ModelResponse]:
    """A `FunctionModel` function named `fn`: one tool call, then a text reply."""

    def fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        last = messages[-1]
        if any(isinstance(part, ToolReturnPart) for part in last.parts):
            return ModelResponse(parts=[TextPart(reply)])
        return ModelResponse(
            parts=[ToolCallPart(tool_name=tool_name, args={"a": 1, "b": 2})]
        )

    return fn


async def _run_turn(
    session_id: str,
    message_id: str,
    *,
    instructions: str,
    tool_name: str,
    prompt: str,
    reply: str,
    extra_attributes: dict[str, str] | None = None,
    service_name: str | None = None,
    include_content: bool = True,
) -> list[ReadableSpan]:
    """Run one instrumented agent turn, returning its finished spans in export order."""
    resource = Resource.create({"service.name": service_name} if service_name else {})
    provider = TracerProvider(resource=resource)
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))

    Agent.instrument_all(
        InstrumentationSettings(
            tracer_provider=provider, include_content=include_content
        )
    )
    try:
        agent: Agent[None, str] = Agent(
            FunctionModel(_model_fn(tool_name, reply)),
            name="agent",
            instructions=instructions,
        )

        @agent.tool_plain(name=tool_name)
        def _tool(a: int, b: int) -> int:
            return a + b

        tracer = provider.get_tracer(_TRACER_NAME)
        with tracer.start_as_current_span(
            TURN_SPAN_NAME,
            attributes={
                ATTR_SESSION_ID: session_id,
                ATTR_MESSAGE_ID: message_id,
                **(extra_attributes or {}),
            },
        ):
            await agent.run(prompt)
    finally:
        Agent.instrument_all(False)  # noqa: FBT003 - pydantic-ai's own positional bool arg

    return exporter.get_finished_spans()


async def turn_payload(
    session_id: str,
    message_id: str,
    *,
    instructions: str = "Be terse.",
    tool_name: str = "add",
    prompt: str = "add 1 and 2",
    reply: str = "three",
    extra_attributes: dict[str, str] | None = None,
    service_name: str | None = None,
    include_content: bool = True,
) -> bytes:
    """One turn's spans as one OTLP/HTTP protobuf export body, without the
    conversation when `include_content` is off."""
    spans = await _run_turn(
        session_id,
        message_id,
        instructions=instructions,
        tool_name=tool_name,
        prompt=prompt,
        reply=reply,
        extra_attributes=extra_attributes,
        service_name=service_name,
        include_content=include_content,
    )
    return encode_spans(spans).SerializeToString()


async def turn_payload_split(
    session_id: str,
    message_id: str,
    *,
    instructions: str = "Be terse.",
    tool_name: str = "add",
    prompt: str = "add 1 and 2",
    reply: str = "three",
) -> tuple[bytes, bytes]:
    """The same turn's spans as two export bodies: children first, `turn` alone second.

    The order a `BatchSpanProcessor` actually exports in, since the `turn`
    span (the outermost one) always ends, and so gets queued for export,
    last.
    """
    spans = await _run_turn(
        session_id,
        message_id,
        instructions=instructions,
        tool_name=tool_name,
        prompt=prompt,
        reply=reply,
    )
    children = [span for span in spans if span.name != TURN_SPAN_NAME]
    turn = [span for span in spans if span.name == TURN_SPAN_NAME]
    return (
        encode_spans(children).SerializeToString(),
        encode_spans(turn).SerializeToString(),
    )


def _any_value(value: object) -> AnyValue:
    if isinstance(value, bool):
        return AnyValue(bool_value=value)
    if isinstance(value, int):
        return AnyValue(int_value=value)
    if isinstance(value, float):
        return AnyValue(double_value=value)
    return AnyValue(string_value=str(value))


def _key_values(values: dict[str, object]) -> list[KeyValue]:
    return [KeyValue(key=k, value=_any_value(v)) for k, v in values.items()]


def node_span(session_id: str, *, parent_span_id: str | None = None) -> SpanRecord:
    """A `node:<id>` span as the app exports it outside any turn, in its own trace."""
    return SpanRecord(
        span_id="00000000000000a1",
        trace_id="000000000000000000000000000000a1",
        parent_span_id=parent_span_id,
        name="node:watch",
        kind=1,
        status_code=0,
        status_message=None,
        start_ns=1_000,
        end_ns=1_000,
        attributes={ATTR_SESSION_ID: session_id},
        resource={"service.name": "dev"},
        scope=_TRACER_NAME,
        session_id=None,
        message_id=None,
    )


def encode_span_records(spans: list[SpanRecord]) -> bytes:
    """Encode stored span rows back into an OTLP/HTTP protobuf export body."""
    request = ExportTraceServiceRequest()
    for row in spans:
        resource_span = request.resource_spans.add()
        resource_span.resource.attributes.extend(_key_values(row.resource))
        scope_span = resource_span.scope_spans.add()
        scope_span.scope.name = row.scope or ""
        span = scope_span.spans.add()
        span.span_id = bytes.fromhex(row.span_id)
        span.trace_id = bytes.fromhex(row.trace_id)
        span.parent_span_id = (
            bytes.fromhex(row.parent_span_id) if row.parent_span_id else b""
        )
        span.name = row.name
        span.kind = row.kind
        span.status.code = row.status_code
        span.status.message = row.status_message or ""
        span.start_time_unix_nano = row.start_ns
        span.end_time_unix_nano = row.end_ns
        span.attributes.extend(_key_values(row.attributes))
    return request.SerializeToString()


async def post_spans(http_client: httpx.AsyncClient, spans: list[SpanRecord]) -> None:
    """Post `spans` to the receiver's `/v1/traces` and require a 200."""
    response = await http_client.post(
        "/v1/traces",
        content=encode_span_records(spans),
        headers={"content-type": "application/x-protobuf"},
    )
    assert response.status_code == httpx.codes.OK
