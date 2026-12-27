"""Tests for the OTLP/HTTP receiver: decode -> store, over ASGITransport."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import pytest
from pydantic import SecretStr

from console.ingest.otlp import decode_traces
from console.store.db import open_db
from console.store.spans import (
    TOOL_DEFINITIONS_ATTR,
    TOOL_DEFINITIONS_HASH_ATTR,
    SpanStore,
)
from tests.helpers.otlp import (
    node_span,
    post_spans,
    turn_payload,
    turn_payload_split,
)

if TYPE_CHECKING:
    from fastapi import FastAPI

    from console.store.sessions import SessionStore
    from tests.fake_app import FakeApp

_PROTOBUF = "application/x-protobuf"


async def _post(
    http_client: httpx.AsyncClient, payload: bytes, *, content_type: str = _PROTOBUF
) -> httpx.Response:
    return await http_client.post(
        "/v1/traces", content=payload, headers={"content-type": content_type}
    )


async def test_post_turn_payload_stores_attributed_rows(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, _fake = console_app
    payload = await turn_payload("s1", "m1")

    response = await _post(http_client, payload)

    assert response.status_code == httpx.codes.OK
    assert response.headers["content-type"].startswith(_PROTOBUF)
    store: SpanStore = app.state.store
    rows = store.spans_for_message("s1", "m1")
    names = {row.name for row in rows}
    assert {"turn", "invoke_agent agent", "execute_tool add"} <= names
    assert any(name.startswith("chat function:fn:") for name in names)
    assert len(rows) == len(decode_traces(payload))
    for row in rows:
        assert row.session_id == "s1"
        assert row.message_id == "m1"


async def test_split_payload_rows_unattributed_until_turn_arrives(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, _fake = console_app
    children_payload, turn_payload_bytes = await turn_payload_split("s1", "m1")
    children = decode_traces(children_payload)

    await _post(http_client, children_payload)

    store: SpanStore = app.state.store
    for record in children:
        stored = store.span(record.span_id)
        assert stored is not None
        assert stored.session_id is None
        assert stored.message_id is None

    await _post(http_client, turn_payload_bytes)

    for record in children:
        stored = store.span(record.span_id)
        assert stored is not None
        assert stored.session_id == "s1"
        assert stored.message_id == "m1"


async def test_ingest_returns_every_row_attributed_by_the_call() -> None:
    db = open_db(Path(":memory:"))
    store = SpanStore(db)
    children_payload, turn_payload_bytes = await turn_payload_split("s1", "m1")
    children = decode_traces(children_payload)
    turn = decode_traces(turn_payload_bytes)

    first = store.ingest(children)
    assert first == []

    second = store.ingest(turn)

    expected_ids = {record.span_id for record in [*children, *turn]}
    assert {record.span_id for record in second} == expected_ids
    for record in second:
        assert record.session_id == "s1"
        assert record.message_id == "m1"
    db.close()


async def test_ingest_attributes_a_lone_node_span_without_a_message_id() -> None:
    db = open_db(Path(":memory:"))
    store = SpanStore(db)

    [returned] = store.ingest([node_span("s1")])

    assert (returned.session_id, returned.message_id) == ("s1", None)
    assert store.spans_for_session("s1") == [returned]
    db.close()


async def test_a_node_span_with_a_parent_waits_for_its_turn(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, _fake = console_app
    _children, turn_bytes = await turn_payload_split("s1", "m1")
    [turn] = decode_traces(turn_bytes)
    nested = replace(
        node_span("s1", parent_span_id=turn.span_id), trace_id=turn.trace_id
    )
    store: SpanStore = app.state.store

    await post_spans(http_client, [nested])

    assert store.spans_for_session("s1") == []

    await _post(http_client, turn_bytes)

    stored = store.span(nested.span_id)
    assert stored is not None
    assert (stored.session_id, stored.message_id) == ("s1", "m1")


async def test_duplicate_post_leaves_row_count_unchanged(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, _fake = console_app
    payload = await turn_payload("s2", "m2")

    await _post(http_client, payload)
    store: SpanStore = app.state.store
    first_count = len(store.spans_for_message("s2", "m2"))

    await _post(http_client, payload)
    second_count = len(store.spans_for_message("s2", "m2"))

    assert first_count == second_count


async def test_wrong_content_type_415(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, _fake = console_app
    payload = await turn_payload("s3", "m3")

    response = await _post(http_client, payload, content_type="application/json")

    unsupported_media_type = 415
    assert response.status_code == unsupported_media_type


async def test_garbage_bytes_400(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, _fake = console_app

    response = await _post(http_client, b"this is not a valid otlp protobuf payload")

    bad_request = 400
    assert response.status_code == bad_request


async def test_decode_traces_probe_payload_shapes() -> None:
    payload = await turn_payload("s4", "m4")

    records = decode_traces(payload)

    root = next(record for record in records if record.name == "turn")
    assert len(root.span_id) == 16
    assert len(root.trace_id) == 32
    assert all(char in "0123456789abcdef" for char in root.span_id)
    assert all(char in "0123456789abcdef" for char in root.trace_id)
    assert root.parent_span_id is None
    assert root.attributes["pypsa_app.session_id"] == "s4"
    assert root.attributes["pypsa_app.message_id"] == "m4"

    invoke = next(record for record in records if record.name == "invoke_agent agent")
    assert invoke.parent_span_id == root.span_id
    assert isinstance(invoke.attributes["gen_ai.aggregated_usage.input_tokens"], int)
    assert isinstance(invoke.attributes["pydantic_ai.all_messages"], str)

    chat = next(record for record in records if record.name.startswith("chat "))
    assert isinstance(chat.attributes["gen_ai.usage.input_tokens"], int)
    assert isinstance(chat.attributes["model_request_parameters"], str)


async def test_spans_for_message_ordered_by_start_ns() -> None:
    db = open_db(Path(":memory:"))
    store = SpanStore(db)
    payload = await turn_payload("s5", "m5")
    store.ingest(decode_traces(payload))

    rows = store.spans_for_message("s5", "m5")

    assert [row.start_ns for row in rows] == sorted(row.start_ns for row in rows)
    db.close()


async def test_turn_spans_lists_turns_across_sessions_ordered_by_start() -> None:
    db = open_db(Path(":memory:"))
    store = SpanStore(db)
    store.ingest(decode_traces(await turn_payload("s6", "m6")))
    store.ingest(decode_traces(await turn_payload("s7", "m7")))

    turns = store.turn_spans()

    assert [row.name for row in turns] == ["turn", "turn"]
    assert {row.session_id for row in turns} == {"s6", "s7"}
    assert [row.start_ns for row in turns] == sorted(row.start_ns for row in turns)

    scoped = store.turn_spans(session_id="s6")
    assert len(scoped) == 1
    assert scoped[0].session_id == "s6"
    db.close()


# receiver token


async def test_token_set_rejects_before_reading_the_body(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, _fake = console_app
    _app.state.config.receiver_token = SecretStr("s3cret")

    response = await _post(http_client, b"not protobuf", content_type="text/plain")

    assert response.status_code == httpx.codes.UNAUTHORIZED


@pytest.mark.parametrize(
    "header", [None, "Bearer wrong", "s3cret", "Basic s3cret", "Bearer "]
)
async def test_token_set_without_the_right_header_returns_401_and_stores_nothing(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp], header: str | None
) -> None:
    app, http_client, _fake = console_app
    app.state.config.receiver_token = SecretStr("s3cret")

    response = await http_client.post(
        "/v1/traces",
        content=await turn_payload("s1", "m1"),
        headers={
            "content-type": _PROTOBUF,
            **({} if header is None else {"authorization": header}),
        },
    )

    assert response.status_code == httpx.codes.UNAUTHORIZED
    assert app.state.store.spans_for_message("s1", "m1") == []


@pytest.mark.parametrize("header", ["Bearer ", "Bearer"])
async def test_empty_bearer_never_matches_an_empty_token(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp], header: str
) -> None:
    app, http_client, _fake = console_app
    app.state.config.receiver_token = SecretStr("")

    response = await http_client.post(
        "/v1/traces",
        content=await turn_payload("s1", "m1"),
        headers={"content-type": _PROTOBUF, "authorization": header},
    )

    assert response.status_code == httpx.codes.UNAUTHORIZED
    assert app.state.store.spans_for_message("s1", "m1") == []


async def test_token_set_with_right_header_stores_rows(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, _fake = console_app
    app.state.config.receiver_token = SecretStr("s3cret")

    response = await http_client.post(
        "/v1/traces",
        content=await turn_payload("s1", "m1"),
        headers={"content-type": _PROTOBUF, "authorization": "Bearer s3cret"},
    )

    assert response.status_code == httpx.codes.OK
    assert app.state.store.spans_for_message("s1", "m1")


def _tool_rows(store: SpanStore) -> list[str]:
    return [
        row["hash"] for row in store._conn.execute("SELECT hash FROM tool_definitions")
    ]


async def test_same_tool_set_is_stored_once_and_spans_carry_the_hash(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, _fake = console_app

    await _post(http_client, await turn_payload("s1", "m1"))
    await _post(http_client, await turn_payload("s2", "m2"))

    store: SpanStore = app.state.store
    with_hash = [
        span
        for span in store.spans_for_session("s1") + store.spans_for_session("s2")
        if TOOL_DEFINITIONS_HASH_ATTR in span.attributes
    ]
    assert with_hash
    hashes = sorted({span.attributes[TOOL_DEFINITIONS_HASH_ATTR] for span in with_hash})
    assert len(hashes) == 1
    assert all(TOOL_DEFINITIONS_ATTR not in span.attributes for span in with_hash)
    # The other row is the request parameters' copy of the tool list.
    assert len(_tool_rows(store)) == 2
    definitions = store.tool_definitions(hashes[0])
    assert definitions is not None
    assert definitions[0]["name"] == "add"
    assert store.tool_definitions("missing") is None
    orphan = replace(with_hash[0], attributes={TOOL_DEFINITIONS_HASH_ATTR: "missing"})
    with pytest.raises(LookupError, match="missing"):
        store.with_tool_definitions(orphan)


async def test_request_parameters_keep_their_tool_lists_as_hashes(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    # pydantic-ai repeats the tool set under `model_request_parameters`.
    app, http_client, _fake = console_app
    payload = await turn_payload("s1", "m1")
    sent = next(r for r in decode_traces(payload) if r.name.startswith("chat "))
    original = sent.attributes["model_request_parameters"]
    assert json.loads(original)["function_tools"]

    await _post(http_client, payload)
    await _post(http_client, await turn_payload("s2", "m2"))

    store: SpanStore = app.state.store
    chats = [
        s
        for s in store.spans_for_session("s1") + store.spans_for_session("s2")
        if s.name.startswith("chat ")
    ]
    stored = [json.loads(c.attributes["model_request_parameters"]) for c in chats]
    refs = {json.dumps(p["function_tools"]) for p in stored}
    assert len(refs) == 1
    assert "parameters_json_schema" not in refs.pop()
    restored = store.with_tool_definitions(
        next(c for c in chats if c.span_id == sent.span_id)
    )
    assert json.loads(restored.attributes["model_request_parameters"]) == json.loads(
        original
    )


async def test_a_changed_tool_set_adds_a_second_row(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, _fake = console_app

    await _post(http_client, await turn_payload("s1", "m1"))
    await _post(http_client, await turn_payload("s2", "m2", tool_name="subtract"))

    # Each set is stored twice: as tool definitions and as the request's list.
    assert len(_tool_rows(app.state.store)) == 4


async def test_a_span_post_marks_an_existing_record_stale_and_creates_none(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, _fake = console_app
    sessions: SessionStore = app.state.sessions
    sessions.put_record("s1", "{}")

    await _post(http_client, await turn_payload("s1", "m1"))
    await _post(http_client, await turn_payload("s2", "m2"))

    assert sessions.record("s1") == ("{}", True)
    assert sessions.record("s2") is None
