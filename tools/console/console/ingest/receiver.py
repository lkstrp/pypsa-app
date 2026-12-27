"""The OTLP receiver: `POST /v1/traces` and its bearer-token dependency."""

from __future__ import annotations

import asyncio
import hmac
import time
from typing import TYPE_CHECKING, Protocol

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceResponse,
)

from console.ingest.otlp import OtlpDecodeError, decode_traces
from console.store.spans import ATTR_GRAPH_HASH

if TYPE_CHECKING:
    from console.ingest.definitions import DefinitionFetcher
    from console.store.graphs import GraphStore
    from console.store.sessions import SessionStore
    from console.store.spans import SpanRecord, SpanStore

_PROTOBUF_CONTENT_TYPE = "application/x-protobuf"
_UNSUPPORTED_MEDIA_TYPE = 415
_BAD_REQUEST = 400


class SpanPublisher(Protocol):
    """Where freshly ingested spans go next; `app.state.broker` satisfies it."""

    def publish(self, spans: list[SpanRecord]) -> None:
        """Hand over the spans the store just attributed to a session."""
        ...


router = APIRouter()


def _require_receiver_token(request: Request) -> None:
    """401 unless the bearer token matches `receiver_token`; a no-op when unset."""
    token = request.app.state.config.receiver_token
    if token is None:
        return
    scheme, _, supplied = request.headers.get("authorization", "").partition(" ")
    expected = token.get_secret_value().encode()
    if (
        scheme.lower() != "bearer"
        or not supplied
        or not hmac.compare_digest(supplied.encode(), expected)
    ):
        raise HTTPException(
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
            detail="unauthorized",
        )


def _decode_or_error(body: bytes) -> list[SpanRecord] | Response:
    """`body`'s decoded spans, or the `_BAD_REQUEST` `Response` to return as-is."""
    try:
        return decode_traces(body)
    except OtlpDecodeError as exc:
        return Response(status_code=_BAD_REQUEST, content=str(exc))


async def _ingest_and_publish(
    store: SpanStore,
    sessions: SessionStore,
    broker: SpanPublisher,
    spans: list[SpanRecord],
) -> None:
    """Ingest `spans` off the event loop, mark their sessions stale, then publish."""
    attributed = await asyncio.to_thread(store.ingest, spans)
    await asyncio.to_thread(
        sessions.mark_stale, {row.session_id for row in attributed if row.session_id}
    )
    broker.publish(attributed)


async def _fetch_unknown_graphs(
    graphs: GraphStore, fetcher: DefinitionFetcher, spans: list[SpanRecord]
) -> None:
    """Mark the graphs `spans` show as seen, and start a fetch for unknown ones."""
    shown = {
        digest
        for span in spans
        if isinstance(digest := span.attributes.get(ATTR_GRAPH_HASH), str)
    }
    if not shown:
        return
    now_ns = time.time_ns()
    missing = await asyncio.to_thread(graphs.touch, shown, now_ns)
    if missing:
        fetcher.start(missing, now_ns)


@router.post("/v1/traces", dependencies=[Depends(_require_receiver_token)])
async def receive_traces(request: Request) -> Response:
    content_type = request.headers.get("content-type", "")
    if not content_type.startswith(_PROTOBUF_CONTENT_TYPE):
        return Response(status_code=_UNSUPPORTED_MEDIA_TYPE)

    decoded = _decode_or_error(await request.body())
    if isinstance(decoded, Response):
        return decoded

    await _ingest_and_publish(
        request.app.state.store,
        request.app.state.sessions,
        request.app.state.broker,
        decoded,
    )
    await _fetch_unknown_graphs(
        request.app.state.graphs, request.app.state.fetcher, decoded
    )
    return Response(
        content=ExportTraceServiceResponse().SerializeToString(),
        media_type=_PROTOBUF_CONTENT_TYPE,
    )
