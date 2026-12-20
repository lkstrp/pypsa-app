"""The span tree and span detail read models."""

from __future__ import annotations

import json
from collections import defaultdict
from typing import TYPE_CHECKING, Any

from console.api.schemas import SpanDetail, SpanNode

if TYPE_CHECKING:
    from console.store.spans import SpanRecord

JSON_ATTRIBUTES: frozenset[str] = frozenset(
    {
        "gen_ai.system_instructions",
        "gen_ai.input.messages",
        "gen_ai.output.messages",
        "gen_ai.tool.definitions",
        "model_request_parameters",
        "pydantic_ai.all_messages",
        "gen_ai.tool.call.arguments",
        "gen_ai.tool.call.result",
        "final_result",
    }
)

_OPERATION_ATTR = "gen_ai.operation.name"
_MODEL_ATTR = "gen_ai.request.model"
_TOOL_NAME_ATTR = "gen_ai.tool.name"
_AGENT_NAME_ATTR = "gen_ai.agent.name"
_INPUT_TOKENS_ATTR = "gen_ai.usage.input_tokens"
_OUTPUT_TOKENS_ATTR = "gen_ai.usage.output_tokens"
_JSON_SCHEMA_ATTR = "logfire.json_schema"


def _duration_ms(span: SpanRecord) -> float:
    return (span.end_ns - span.start_ns) / 1e6


def _span_node(span: SpanRecord, children: list[SpanNode]) -> SpanNode:
    return SpanNode(
        span_id=span.span_id,
        parent_span_id=span.parent_span_id,
        name=span.name,
        operation=span.attributes.get(_OPERATION_ATTR),
        kind=span.kind,
        status_code=span.status_code,
        start_ns=span.start_ns,
        end_ns=span.end_ns,
        duration_ms=_duration_ms(span),
        model=span.attributes.get(_MODEL_ATTR),
        tool_name=span.attributes.get(_TOOL_NAME_ATTR),
        agent_name=span.attributes.get(_AGENT_NAME_ATTR),
        input_tokens=span.attributes.get(_INPUT_TOKENS_ATTR),
        output_tokens=span.attributes.get(_OUTPUT_TOKENS_ATTR),
        children=children,
    )


def span_summary(span: SpanRecord) -> SpanNode:
    """One span's `SpanNode` alone, no children - the live stream's per-span frames."""
    return _span_node(span, [])


def build_tree(spans: list[SpanRecord]) -> list[SpanNode]:
    """Nest `spans` by `parent_span_id`; a span whose parent is missing is a root.

    Lets a partially ingested trace still render instead of vanishing. Roots
    and each span's children are ordered by `start_ns`.
    """
    known_ids = {span.span_id for span in spans}
    children_by_parent: dict[str | None, list[SpanRecord]] = defaultdict(list)
    for span in spans:
        parent = span.parent_span_id
        if parent is not None and parent not in known_ids:
            parent = None
        children_by_parent[parent].append(span)

    for group in children_by_parent.values():
        group.sort(key=lambda span: span.start_ns)

    def build(span: SpanRecord) -> SpanNode:
        return _span_node(
            span, [build(child) for child in children_by_parent.get(span.span_id, [])]
        )

    return [build(span) for span in children_by_parent.get(None, [])]


def _json_attribute_names(span: SpanRecord) -> frozenset[str]:
    """`JSON_ATTRIBUTES` plus the keys named in the span's `logfire.json_schema`."""
    schema_raw = span.attributes.get(_JSON_SCHEMA_ATTR)
    if not isinstance(schema_raw, str):
        return JSON_ATTRIBUTES
    try:
        schema = json.loads(schema_raw)
    except json.JSONDecodeError:
        return JSON_ATTRIBUTES
    properties = schema.get("properties") if isinstance(schema, dict) else None
    if not isinstance(properties, dict):
        return JSON_ATTRIBUTES
    return JSON_ATTRIBUTES | frozenset(properties)


def _decoded_attributes(span: SpanRecord) -> dict[str, Any]:
    """`span.attributes`, JSON-decoding the names `_json_attribute_names` picks out.

    A value that fails to decode (or isn't a string) is kept as-is - the
    fallback the spec calls for.
    """
    names = _json_attribute_names(span)
    decoded: dict[str, Any] = {}
    for key, value in span.attributes.items():
        if key in names and isinstance(value, str):
            try:
                decoded[key] = json.loads(value)
            except json.JSONDecodeError:
                decoded[key] = value
        else:
            decoded[key] = value
    return decoded


def span_detail(span: SpanRecord) -> SpanDetail:
    """One span's full detail, with its JSON-carrying attributes decoded."""
    return SpanDetail(
        span_id=span.span_id,
        parent_span_id=span.parent_span_id,
        name=span.name,
        operation=span.attributes.get(_OPERATION_ATTR),
        kind=span.kind,
        status_code=span.status_code,
        start_ns=span.start_ns,
        end_ns=span.end_ns,
        duration_ms=_duration_ms(span),
        model=span.attributes.get(_MODEL_ATTR),
        tool_name=span.attributes.get(_TOOL_NAME_ATTR),
        agent_name=span.attributes.get(_AGENT_NAME_ATTR),
        input_tokens=span.attributes.get(_INPUT_TOKENS_ATTR),
        output_tokens=span.attributes.get(_OUTPUT_TOKENS_ATTR),
        session_id=span.session_id,
        message_id=span.message_id,
        trace_id=span.trace_id,
        status_message=span.status_message,
        scope=span.scope,
        attributes=_decoded_attributes(span),
        resource=span.resource,
    )
