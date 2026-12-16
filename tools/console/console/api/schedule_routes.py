"""Routes for schedules, batches and settings."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import PlainTextResponse

from console.api.cron import next_fire, parse_cron
from console.api.schedules import SettingsOut, price_roles
from console.api.schemas import BatchBranches, BatchRow, BranchView, batch_row
from console.evals.branching import BranchNode  # noqa: TC001 - used at runtime
from console.evals.digest import build as build_digest
from console.evals.gate import regression_gate
from console.evals.records import (
    TrialRow,
    stored_trees,
    tree_from_json,
    trial_row,
    trial_rows,
)
from console.evals.report import BatchManifest, CommitDrift
from console.store.schedules import (  # noqa: TC001 - FastAPI reads annotations
    Schedule,
    ScheduleIn,
    Settings,
)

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


@router.get("/api/batches")
async def list_batches(
    request: Request, schedule_id: int | None = None
) -> list[BatchRow]:
    return [batch_row(r) for r in request.app.state.batches.batch_rows(schedule_id)]


def _view(node: BranchNode, rows: dict[str, TrialRow]) -> BranchView:
    row = rows.get(node.name) if node.name else None
    return BranchView(
        point=node.point,
        answer=node.answer,
        state=node.state,
        name=node.name,
        reason=node.reason,
        status=row.status if row else None,
        passed=row.passed if row else None,
        error=row.error if row else None,
        session_id=row.session_id if row else None,
        children=[_view(child, rows) for child in node.children],
    )


@router.get("/api/batches/{batch}/branches")
async def batch_branches(request: Request, batch: str) -> list[BatchBranches]:
    store = request.app.state.batches
    if store.batch_row(batch) is None:
        raise HTTPException(_NOT_FOUND, "unknown batch")
    rows = {r.interview: r for r in map(trial_row, store.rows(batch))}
    return [
        BatchBranches(
            case_name=case, trial_index=index, tree=_view(tree_from_json(tree), rows)
        )
        for case, index, tree in store.trees(batch)
    ]


@router.get("/api/batches/{batch}/digest", response_class=PlainTextResponse)
async def batch_digest(request: Request, batch: str) -> PlainTextResponse:
    """The batch's markdown digest, built from its stored rows."""
    store = request.app.state.batches
    row = store.batch_row(batch)
    if row is None:
        raise HTTPException(_NOT_FOUND, "unknown batch")
    manifest = BatchManifest.model_validate_json(row.manifest)
    if row.commit_drift:
        manifest.commit_drift = CommitDrift.model_validate_json(row.commit_drift)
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


def _settings_out(request: Request) -> SettingsOut:
    config = request.app.state.config
    settings = request.app.state.schedules.settings(config.priced_models())
    return SettingsOut(**settings.model_dump(), price_roles=price_roles(config))


@router.get("/api/settings")
async def get_settings(request: Request) -> SettingsOut:
    return _settings_out(request)


@router.put("/api/settings")
async def put_settings(request: Request, data: Settings) -> SettingsOut:
    request.app.state.schedules.put_settings(
        data, request.app.state.config.priced_models()
    )
    return _settings_out(request)
