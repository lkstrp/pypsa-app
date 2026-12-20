"""Tests for the span tree and span detail routes, on the generated fixtures."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx

from tests.helpers.otlp import post_spans
from tests.helpers.span_fixtures import load_fixture

if TYPE_CHECKING:
    from fastapi import FastAPI

    from tests.fake_app import FakeApp

Harness = tuple["FastAPI", httpx.AsyncClient, "FakeApp"]


async def test_span_detail_puts_the_tool_definitions_back(console_app: Harness) -> None:
    _app, http_client, _fake = console_app
    spans = load_fixture("content")
    await post_spans(http_client, spans)
    chat = next(s for s in spans if s.name.startswith("chat"))

    response = await http_client.get(f"/api/spans/{chat.span_id}")

    assert response.status_code == httpx.codes.OK
    attributes = response.json()["attributes"]
    definitions = attributes["gen_ai.tool.definitions"]
    assert isinstance(definitions, list)
    assert {d["name"] for d in definitions} >= {"settle_spec", "create_chart"}
    assert "pypsa_console.tool_definitions_hash" not in attributes


async def test_span_tree_nests_by_parent_and_unknown_pair_404s(
    console_app: Harness,
) -> None:
    _app, http_client, _fake = console_app
    spans = load_fixture("content")
    await post_spans(http_client, spans)
    turn = next(s for s in spans if s.name == "turn")

    response = await http_client.get(
        f"/api/sessions/{turn.session_id}/turns/{turn.message_id}/spans"
    )

    assert response.status_code == httpx.codes.OK
    tree = response.json()
    assert [root["name"] for root in tree] == ["turn"]
    invoke = tree[0]["children"]
    assert [node["name"] for node in invoke] == ["invoke_agent agent"]
    assert {c["name"] for c in invoke[0]["children"]} == {
        "chat scripted",
        "execute_tool ask",
    }

    def nonnegative(nodes: list[dict[str, Any]]) -> bool:
        return all(n["duration_ms"] >= 0 and nonnegative(n["children"]) for n in nodes)

    assert nonnegative(tree)
    missing = await http_client.get("/api/sessions/nope/turns/nope/spans")
    assert missing.status_code == httpx.codes.NOT_FOUND


async def test_span_detail_decodes_json_attributes_and_404s_on_a_missing_span(
    console_app: Harness,
) -> None:
    _app, http_client, _fake = console_app
    spans = load_fixture("content")
    await post_spans(http_client, spans)
    chat = next(s for s in spans if s.name.startswith("chat"))

    response = await http_client.get(f"/api/spans/{chat.span_id}")

    assert response.status_code == httpx.codes.OK
    detail = response.json()
    instructions = detail["attributes"]["gen_ai.system_instructions"]
    assert isinstance(instructions, list)
    assert all(isinstance(item, dict) for item in instructions)
    assert isinstance(detail["attributes"]["gen_ai.input.messages"], list)
    assert detail["input_tokens"] is not None
    missing = await http_client.get("/api/spans/does-not-exist")
    assert missing.status_code == httpx.codes.NOT_FOUND
