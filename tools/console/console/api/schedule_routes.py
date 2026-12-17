"""Routes for schedules, batches and settings."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import PlainTextResponse

from console.api.branch_view import branch_view
from console.api.cron import next_fire, parse_cron
from console.api.results_routes import _numbers, _rows, manifest_of, record_of
from console.api.schedules import LastAA, SettingsOut, price_roles
from console.api.schemas import BatchBranches, BatchRow, batch_row
from console.evals.digest import build as build_digest
from console.evals.gate import regression_gate
from console.evals.records import (
    stored_trees,
    tree_from_json,
    trial_row,
    trial_rows,
)
from console.store.schedules import (  # noqa: TC001 - FastAPI reads annotations
    Schedule,
    ScheduleIn,
    Settings,
)

if TYPE_CHECKING:
    from console.evals.digest import AASplit
    from console.store.batches import BatchRecord

_NOT_FOUND = 404
_CONFLICT = 409
_UNPROCESSABLE = 422

router = APIRouter()


def _validate(data: ScheduleIn) -> None:
    try:
        next_fire(parse_cron(data.schedule), datetime.now(UTC))
    except ValueError as exc:
        raise HTTPException(_UNPROCESSABLE, f"bad cron: {exc}") from exc


def _schedule(request: Request, schedule_id: int) -> Schedule:
    found = request.app.state.schedules.get(schedule_id)
    if found is None:
        raise HTTPException(_NOT_FOUND, "unknown schedule")
    return found  # type: ignore[no-any-return]


@router.get("/api/schedules")
async def list_schedules(request: Request) -> list[Schedule]:
    request.app.state.schedules.seed_defaults()
    return request.app.state.schedules.list()  # type: ignore[no-any-return]


@router.post("/api/schedules", status_code=201)
async def create_schedule(request: Request, data: ScheduleIn) -> Schedule:
    _validate(data)
    return request.app.state.schedules.create(data)  # type: ignore[no-any-return]


@router.put("/api/schedules/{schedule_id}")
async def update_schedule(
    request: Request, schedule_id: int, data: ScheduleIn
) -> Schedule:
    _validate(data)
    updated = request.app.state.schedules.update(schedule_id, data)
    if updated is None:
        raise HTTPException(_NOT_FOUND, "unknown schedule")
    return updated  # type: ignore[no-any-return]


@router.delete("/api/schedules/{schedule_id}", status_code=204)
async def delete_schedule(request: Request, schedule_id: int) -> Response:
    if not request.app.state.schedules.delete(schedule_id):
        raise HTTPException(_NOT_FOUND, "unknown schedule")
    return Response(status_code=204)


@router.post("/api/schedules/{schedule_id}/run", status_code=202)
async def run_schedule(request: Request, schedule_id: int) -> BatchRow:
    schedule = _schedule(request, schedule_id)
    record = await request.app.state.runner.enqueue(
        schedule, now=datetime.now(UTC), force=True
    )
    return batch_row(record)


@router.get("/api/batches/{batch}/branches")
async def batch_branches(request: Request, batch: str) -> list[BatchBranches]:
    store = request.app.state.batches
    if store.batch_row(batch) is None:
        raise HTTPException(_NOT_FOUND, "unknown batch")
    rows = {r.interview: r for r in map(trial_row, store.rows(batch))}
    return [
        BatchBranches(
            case_name=case,
            trial_index=index,
            tree=branch_view(tree_from_json(tree), rows),
        )
        for case, index, tree in store.trees(batch)
    ]


@router.get("/api/batches/{batch}/digest", response_class=PlainTextResponse)
async def batch_digest(request: Request, batch: str) -> PlainTextResponse:
    """Return the batch's markdown digest, built from its stored rows."""
    store = request.app.state.batches
    manifest = manifest_of(record_of(request, batch))
    rows = trial_rows(store, batch)
    gate = regression_gate(rows, manifest.gate_k, manifest.gate_threshold)
    text = build_digest(manifest, rows, gate, stored_trees(store, batch))
    return PlainTextResponse(text, media_type="text/markdown")


@router.post("/api/batches/{batch}/cancel")
async def cancel_batch(request: Request, batch: str) -> BatchRow:
    if request.app.state.batches.batch_row(batch) is None:
        raise HTTPException(_NOT_FOUND, "unknown batch")
    if not await request.app.state.runner.cancel(batch):
        raise HTTPException(_CONFLICT, "batch already ended")
    return batch_row(request.app.state.batches.batch_row(batch))


def _last_aa(request: Request) -> LastAA | None:
    """Return the newest finished A/A batch with a split.

    One without a counted trial in both halves is skipped.
    """
    for record in request.app.state.batches.finished_aa():
        # Read through the batch-numbers cache: a finished batch never changes.
        split = _numbers(request, record, _rows(request, record)).aa
        if split is not None:
            return _to_last_aa(record, split)
    return None


def _to_last_aa(record: BatchRecord, split: AASplit) -> LastAA:
    return LastAA(
        batch=record.batch,
        finished_at=record.finished_at,
        rate_a=split.rate_a,
        rate_b=split.rate_b,
        diff=split.diff,
        interval=split.interval,
    )


def _settings_out(request: Request) -> SettingsOut:
    config = request.app.state.config
    settings = request.app.state.schedules.settings(config.priced_models())
    return SettingsOut(
        **settings.model_dump(),
        price_roles=price_roles(config),
        last_aa=_last_aa(request),
    )


@router.get("/api/settings")
async def get_settings(request: Request) -> SettingsOut:
    return _settings_out(request)


@router.put("/api/settings")
async def put_settings(request: Request, data: Settings) -> SettingsOut:
    request.app.state.schedules.put_settings(
        data, request.app.state.config.priced_models()
    )
    return _settings_out(request)
