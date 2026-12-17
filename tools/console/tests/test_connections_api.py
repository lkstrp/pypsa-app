"""`GET /api/settings/connections` and the telemetry level it infers."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import httpx
from pydantic import SecretStr

from console.api.connections import telemetry_level
from console.store.reports import FeedbackIn
from console.store.spans import SpanRecord
from tests.helpers.otlp import turn_payload

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import FastAPI

    from tests.fake_app import FakeApp

    Harness = tuple[FastAPI, httpx.AsyncClient, FakeApp]


def _span(attributes: dict[str, Any]) -> SpanRecord:
    return SpanRecord(
        span_id="s",
        trace_id="t",
        parent_span_id=None,
        name="chat",
        kind=1,
        status_code=0,
        status_message=None,
        start_ns=0,
        end_ns=1,
        attributes=attributes,
        resource={},
        scope=None,
        session_id=None,
        message_id=None,
    )


def _report(service: str) -> FeedbackIn:
    return FeedbackIn.model_validate(
        {
            "kind": "bug",
            "comment": "c",
            "context": {
                "service_name": service,
                "mode": "server",
                "app_version": "1",
                "route": "/",
                "user_agent": "ua",
            },
        }
    )


async def _connections(http: httpx.AsyncClient) -> dict[str, Any]:
    response = await http.get("/api/settings/connections")
    assert response.status_code == 200
    body: dict[str, Any] = response.json()
    return body


def test_telemetry_level_reads_content_from_message_parts() -> None:
    content = '[{"role": "user", "parts": [{"type": "text", "content": "hi"}]}]'
    metadata = '[{"role": "user", "parts": [{"type": "text"}]}]'

    assert telemetry_level([_span({"gen_ai.input.messages": content})]) == "content"
    assert telemetry_level([_span({"pydantic_ai.all_messages": metadata})]) == (
        "metadata"
    )
    assert telemetry_level([_span({"gen_ai.operation.name": "chat"})]) == "metadata"
    assert telemetry_level([]) == "metadata"


async def test_a_healthy_app_shows_its_url_version_and_admin(
    console_app: Harness,
) -> None:
    app, http, fake = console_app
    fake.app_version = "1.2.3"

    body = await _connections(http)

    assert body["app_url"] == app.state.config.app_url
    assert body["app_version"] == "1.2.3"
    assert body["admin"] is True
    assert body["app_error"] is None


async def test_an_account_without_admin_rights_shows_admin_off(
    console_app: Harness,
) -> None:
    _, http, fake = console_app
    fake.admin = False

    assert (await _connections(http))["admin"] is False


async def test_a_failing_app_shows_its_error_instead_of_a_5xx(
    console_app: Harness,
) -> None:
    _, http, fake = console_app
    fake.version_queue = [500]

    body = await _connections(http)

    assert body["app_version"] is None
    assert body["admin"] is None
    assert body["app_error"]


async def test_a_non_json_version_page_shows_an_error_instead_of_a_5xx(
    console_app: Harness,
) -> None:
    _, http, fake = console_app
    fake.version_queue = [httpx.Response(200, text="<html>proxy</html>")]

    body = await _connections(http)

    assert body["app_version"] is None
    assert body["app_error"]


async def test_telemetry_shows_each_sources_level_from_its_newest_turn(
    console_app: Harness,
) -> None:
    _, http, _ = console_app
    for service, content in (("full", True), ("lean", False)):
        payload = await turn_payload(
            str(uuid4()), "m1", service_name=service, include_content=content
        )
        await http.post(
            "/v1/traces",
            content=payload,
            headers={"content-type": "application/x-protobuf"},
        )

    telemetry = (await _connections(http))["telemetry"]

    assert [(t["source"], t["level"]) for t in telemetry] == [
        ("full", "content"),
        ("lean", "metadata"),
    ]
    assert all(t["last_seen"] for t in telemetry)


async def test_without_turns_telemetry_is_empty(console_app: Harness) -> None:
    _, http, _ = console_app

    assert (await _connections(http))["telemetry"] == []


async def test_key_flags_follow_the_config(
    console_app: Harness, tmp_path: Path
) -> None:
    app, http, _ = console_app
    app.state.config.assistant_from_data_dir = tmp_path / "nowhere"

    unset = await _connections(http)
    app.state.config.sim_api_key = "sk"
    app.state.config.receiver_token = SecretStr("tok")
    set_ = await _connections(http)

    flags = ("sim_key_set", "judge_key_set", "receiver_token_set")
    assert [unset[f] for f in flags] == [False, False, False]
    assert [set_[f] for f in flags] == [True, True, True]


async def test_sim_and_judge_keys_fall_back_on_the_assistant_provider(
    console_app: Harness, tmp_path: Path
) -> None:
    app, http, _ = console_app
    config = app.state.config
    config.assistant_from_data_dir = tmp_path / "nowhere"
    config.assistant_base_url = "http://llm"
    config.assistant_models = "m"
    config.assistant_api_key = "sk"

    body = await _connections(http)

    assert [body["sim_key_set"], body["judge_key_set"]] == [True, True]


async def test_untrusted_senders_counts_distinct_recent_untrusted_sources(
    console_app: Harness,
) -> None:
    app, http, _ = console_app
    feedback = app.state.feedback
    for service, trusted in (("a", False), ("a", False), ("b", False), ("c", True)):
        feedback.add(_report(service), trusted=trusted, decoded_images=[])
    old = feedback.add(_report("d"), trusted=False, decoded_images=[])
    stale = (datetime.now(UTC) - timedelta(days=8)).isoformat()
    with app.state.db.lock, app.state.db.conn:
        app.state.db.conn.execute(
            "UPDATE feedback SET received_at = ? WHERE id = ?", (stale, old)
        )

    assert (await _connections(http))["untrusted_senders_week"] == 2
