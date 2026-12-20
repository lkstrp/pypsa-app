"""Tests for GET /api/sessions/{id}/conversation over spans posted through OTLP."""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import uuid4

import httpx

from console.api.conversation import build_conversation
from tests.helpers.otlp import post_spans
from tests.helpers.span_fixtures import CONTENT_ID, load_fixture

if TYPE_CHECKING:
    from fastapi import FastAPI

    from tests.fake_app import FakeApp


async def test_conversation_returns_the_fixtures_turns(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, _fake = console_app
    spans = load_fixture("content")
    await post_spans(http_client, spans)
    expected = build_conversation(CONTENT_ID, spans)

    response = await http_client.get(f"/api/sessions/{CONTENT_ID}/conversation")

    assert response.status_code == httpx.codes.OK
    body = response.json()
    assert body["level"] == "content"
    assert [t["trace_id"] for t in body["turns"]] == [
        t.trace_id for t in expected.turns
    ]
    assert len(body["turns"]) == len(expected.turns) > 0


async def test_conversation_404s_without_spans(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, _fake = console_app

    response = await http_client.get(f"/api/sessions/{uuid4()}/conversation")

    assert response.status_code == httpx.codes.NOT_FOUND
