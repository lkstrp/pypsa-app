"""The overview route over the console's test client."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from console.evals.records import record
from console.store.schedules import ScheduleStore
from console.store.spans import SpanRecord
from tests.test_results_api import _outcome, _queue, seed_scenario

if TYPE_CHECKING:
    import httpx
    from fastapi import FastAPI

    from tests.fake_app import FakeApp

    Client = tuple[FastAPI, httpx.AsyncClient, FakeApp]

_T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _span(span_id: str, service: str) -> SpanRecord:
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
        resource={"service.name": service},
        scope=None,
        session_id=None,
        message_id=None,
    )


async def test_an_empty_store_gives_an_empty_overview(console_app: Client) -> None:
    app, http, _ = console_app
    app.state.schedules = ScheduleStore(app.state.db)

    body = (await http.get("/api/overview")).json()

    assert body == {
        "tiers": [],
        "active": [],
        "new_reports": 0,
        "unlabelled_reviews": None,
        "sources": [],
    }


async def test_the_overview_shows_each_tier_its_queue_reports_and_sources(
    console_app: Client,
) -> None:
    app, http, _ = console_app
    scenario = await seed_scenario(console_app)
    store = app.state.batches
    at = _T0 + timedelta(days=3)
    _queue(store, "cap", at, None)
    store.set_state("cap", "running")
    record(store, "cap", _outcome("cap", "C", tier="capability"), "C-k", 0)
    store.finish_batch("cap", at + timedelta(minutes=5))
    store.set_state("cap", "finished")
    app.state.store.ingest([_span("a", "zeta"), _span("b", "alpha")])

    body = (await http.get("/api/overview")).json()

    assert [(t["tier"], t["batch"]["batch"]) for t in body["tiers"]] == [
        ("regression", scenario.second),
        ("capability", "cap"),
    ]
    assert [b["batch"] for b in body["active"]] == [scenario.queued]
    assert body["active"][0]["progress"]["recorded"] == 0
    assert body["new_reports"] == 1
    assert body["unlabelled_reviews"] is None
    assert [s["source"] for s in body["sources"]] == ["alpha", "zeta"]
