"""Span store reads beyond the receiver's: the last span per source."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

from console.store.db import open_db
from console.store.spans import SESSION_MODELS_SQL, SpanRecord, SpanStore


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
    newest = db.conn.execute("SELECT MAX(received_ns) FROM spans").fetchone()[0]
    assert set(found.values()) == {newest}
    db.close()


def test_sessions_with_spans_takes_more_ids_than_sqlite_variables() -> None:
    db = open_db(Path(":memory:"))
    store = SpanStore(db)
    store.ingest([_span("a", {})])
    db.conn.execute("UPDATE spans SET session_id = 's-1'")
    ids = [f"s-{n}" for n in range(40_000)]

    assert store.sessions_with_spans(ids) == {"s-1"}
    db.close()


def test_spans_for_session_orders_by_start_ns() -> None:
    db = open_db(Path(":memory:"))
    store = SpanStore(db)
    turn = replace(
        _span("turn", {}),
        name="turn",
        start_ns=5,
        attributes={"pypsa_app.session_id": "s1", "pypsa_app.message_id": "m1"},
    )
    child = replace(_span("child", {}), start_ns=2)
    other = replace(_span("other", {}), trace_id="x", start_ns=1)
    store.ingest([turn, child, other])

    found = store.spans_for_session("s1")

    assert [span.span_id for span in found] == ["child", "turn"]
    assert store.spans_for_session("nope") == []


def test_session_models_reads_the_model_index_not_the_attributes() -> None:
    db = open_db(Path(":memory:"))
    store = SpanStore(db)
    store.ingest(
        [
            replace(_span("a", {}), attributes={"gen_ai.request.model": "m2"}),
            replace(_span("b", {}), attributes={"gen_ai.request.model": "m1"}),
            replace(_span("c", {}), attributes={"other": 1}),
        ]
    )
    db.conn.execute("UPDATE spans SET session_id = 's-1' WHERE span_id != 'b'")

    assert store.session_models() == ("m2",)
    db.conn.execute("UPDATE spans SET session_id = 's-1'")
    assert store.session_models() == ("m1", "m2")
    plan = " ".join(
        str(row[-1])
        for row in db.conn.execute(f"EXPLAIN QUERY PLAN {SESSION_MODELS_SQL}")
    )
    assert "COVERING INDEX spans_session_model" in plan
    db.close()
