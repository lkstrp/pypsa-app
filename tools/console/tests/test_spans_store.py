"""Span store reads beyond the receiver's: the last span per source."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from console.store.db import open_db
from console.store.spans import SpanRecord, SpanStore


def _span(span_id: str, resource: dict[str, Any]) -> SpanRecord:
    return SpanRecord(
        span_id=span_id,
        trace_id="t",
        parent_span_id=None,
        name="n",
        kind=1,
        status_code=0,
        status_message=None,
        start_ns=1,
        end_ns=2,
        attributes={},
        resource=resource,
        scope=None,
        session_id=None,
        message_id=None,
    )


def test_last_span_by_source_groups_and_falls_back_to_unknown() -> None:
    db = open_db(Path(":memory:"))
    store = SpanStore(db)
    store.ingest([_span("a", {"service.name": "app"}), _span("b", {})])
    store.ingest([_span("c", {"service.name": "app"}), _span("d", {"x": 1})])

    found = store.last_span_by_source()

    assert set(found) == {"app", "unknown"}
    assert set(found.values()) == {store.last_received_ns()}
    db.close()


def test_sessions_with_spans_takes_more_ids_than_sqlite_variables() -> None:
    db = open_db(Path(":memory:"))
    store = SpanStore(db)
    store.ingest([_span("a", {})])
    db.conn.execute("UPDATE spans SET session_id = 's-1'")
    ids = [f"s-{n}" for n in range(40_000)]

    assert store.sessions_with_spans(ids) == {"s-1"}
    db.close()
