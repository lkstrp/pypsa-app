"""The read-only connections card: what the console reaches and how it is set up."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

import httpx
from fastapi import APIRouter, Request
from pydantic import BaseModel

from console.client import AppError
from console.llm import sim_config

if TYPE_CHECKING:
    from console.store.spans import SpanRecord

_NS = 1_000_000_000
_MESSAGE_ATTRIBUTES = (
    "gen_ai.input.messages",
    "gen_ai.output.messages",
    "pydantic_ai.all_messages",
)
# Message parts keep these keys only at content level.
_CONTENT_KEYS = ("content", "arguments", "result")

TelemetryLevel = Literal["content", "metadata"]

router = APIRouter()


class SourceTelemetry(BaseModel):
    source: str
    level: TelemetryLevel
    last_seen: datetime


class Connections(BaseModel):
    """Reachability of the app and its sources.

    `app_version` and `admin` are None when the app could not answer, with
    the reason in `app_error`.
    """

    app_url: str
    app_version: str | None = None
    admin: bool | None = None
    app_error: str | None = None
    telemetry: list[SourceTelemetry]
    sim_key_set: bool
    # The judge runs on the sim endpoint with the sim key.
    judge_key_set: bool
    receiver_token_set: bool
    untrusted_senders_week: int


def _messages(value: Any) -> list[Any]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return []
    return value if isinstance(value, list) else []


def _has_content(value: Any) -> bool:
    for message in _messages(value):
        parts = message.get("parts") if isinstance(message, dict) else None
        for part in parts if isinstance(parts, list) else []:
            if isinstance(part, dict) and any(key in part for key in _CONTENT_KEYS):
                return True
    return False


def telemetry_level(spans: list[SpanRecord]) -> TelemetryLevel:
    """Return the telemetry level the spans carry.

    `content` when any span's messages carry the conversation itself, else
    `metadata`.
    """
    for span in spans:
        if any(_has_content(span.attributes.get(n)) for n in _MESSAGE_ATTRIBUTES):
            return "content"
    return "metadata"


def _telemetry(request: Request) -> list[SourceTelemetry]:
    store = request.app.state.store
    return [
        SourceTelemetry(
            source=source,
            level=telemetry_level(store.spans_for_trace(turn.trace_id)),
            last_seen=datetime.fromtimestamp(turn.start_ns / _NS, tz=UTC),
        )
        for source, turn in sorted(store.newest_turn_by_source().items())
    ]


@router.get("/api/settings/connections")
async def get_connections(request: Request) -> Connections:
    config = request.app.state.config
    client = request.app.state.client
    version: str | None = None
    admin: bool | None = None
    error: str | None = None
    try:
        version = (await client.version()).get("version")
        admin = await client.has_admin()
    # ValueError: a version body that isn't JSON, e.g. a proxy's HTML page.
    except (AppError, httpx.HTTPError, ValueError) as exc:
        error = str(exc) or type(exc).__name__
    cutoff = datetime.now(UTC) - timedelta(days=7)
    # The sim falls back on the assistant's provider, which may read the data dir.
    sim_key_set = bool((await asyncio.to_thread(sim_config, config)).sim_api_key)
    return Connections(
        app_url=config.app_url,
        app_version=version,
        admin=admin,
        app_error=error,
        telemetry=await asyncio.to_thread(_telemetry, request),
        sim_key_set=sim_key_set,
        judge_key_set=sim_key_set,
        receiver_token_set=config.receiver_token is not None,
        untrusted_senders_week=await asyncio.to_thread(
            request.app.state.feedback.untrusted_senders_since, cutoff
        ),
    )
