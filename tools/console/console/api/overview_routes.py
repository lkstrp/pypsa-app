"""The overview route: the latest batch per tier, the queue and the inputs' health."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from fastapi import APIRouter, Request

from console.api.results_routes import summarize
from console.api.results_schemas import Overview, SourceHealth, TierLatest
from console.api.review import review_queue

_TIERS = ("regression", "capability")
_NS = 1_000_000_000

router = APIRouter()


@router.get("/api/overview")
async def get_overview(request: Request) -> Overview:
    batches = request.app.state.batches
    tiers = []
    for tier in _TIERS:
        record = batches.last_finished_with_tier(tier)
        if record is not None:
            tiers.append(TierLatest(tier=tier, batch=summarize(request, record)))
    spans = request.app.state.store.last_span_by_source()
    queue = await asyncio.to_thread(review_queue, request.app.state)
    return Overview(
        tiers=tiers,
        active=[summarize(request, r) for r in batches.active()],
        new_reports=request.app.state.feedback.unseen_count(),
        unlabelled_reviews=queue.total - queue.labelled,
        sources=[
            SourceHealth(
                source=name,
                last_span_at=datetime.fromtimestamp(ns / _NS, tz=UTC),
            )
            for name, ns in sorted(spans.items())
        ],
    )
