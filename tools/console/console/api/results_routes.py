"""Routes for batch results: list, detail, trials and compare."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request

from console.api.results_schemas import (
    BatchDetail,
    BatchSummary,
    ChangeSummary,
    ExpectationView,
    Progress,
    TrialView,
)
from console.api.schemas import batch_row
from console.evals import results
from console.evals.gate import regression_gate
from console.evals.pins import models_label
from console.evals.records import TrialRow, trial_rows
from console.evals.report import BatchManifest, CommitDrift
from console.evals.results import BatchChange, BatchNumbers  # noqa: TC001
from console.store.batches import BatchRecord  # noqa: TC001 - used at runtime

_NOT_FOUND = 404

router = APIRouter()


def record_of(request: Request, batch: str) -> BatchRecord:
    found = request.app.state.batches.batch_row(batch)
    if found is None:
        raise HTTPException(_NOT_FOUND, "unknown batch")
    return found  # type: ignore[no-any-return]


def manifest_of(record: BatchRecord) -> BatchManifest:
    manifest = BatchManifest.model_validate_json(record.manifest)
    if record.commit_drift:
        manifest.commit_drift = CommitDrift.model_validate_json(record.commit_drift)
    return manifest


def _numbers(
    request: Request, record: BatchRecord, rows: list[TrialRow]
) -> BatchNumbers:
    """Return batch numbers from the cache, judged by the manifest's frozen gate.

    Judging by that gate keeps them in agreement with the batch's digest and
    exit code.
    """

    def build() -> BatchNumbers:
        manifest = manifest_of(record)
        gate = regression_gate(rows, manifest.gate_k, manifest.gate_threshold)
        return results.batch_numbers(manifest, rows, gate)

    cached: BatchNumbers = request.app.state.results.numbers(record, rows, build)
    return cached


def _change(
    request: Request, record: BatchRecord, rows: list[TrialRow]
) -> BatchChange | None:
    """Return the change against the previous batch of the same schedule or tier."""
    if not rows:
        return None
    store = request.app.state.batches
    previous = store.previous_batch(record.batch)
    if previous is None:
        return None
    cache = request.app.state.results

    def build() -> BatchChange:
        return results.compare(
            previous.batch, _rows(request, previous), record.batch, rows
        )

    found: BatchChange = cache.change(record, rows, previous, build)
    return found


def _rows(request: Request, record: BatchRecord) -> list[TrialRow]:
    """Return the batch's rows, reloaded when its interview count moves."""
    store = request.app.state.batches
    count = store.recorded_count(record.batch)
    found: list[TrialRow] = request.app.state.results.rows(
        record, count, lambda: trial_rows(store, record.batch)
    )
    return found


def _build(
    request: Request, record: BatchRecord
) -> tuple[BatchSummary, BatchChange | None]:
    store = request.app.state.batches
    manifest = manifest_of(record)
    rows = _rows(request, record)
    change = _change(request, record, rows)
    schedule = (
        None
        if record.schedule_id is None
        else request.app.state.schedules.get(record.schedule_id)
    )
    progress = (
        Progress(
            recorded=store.recorded_count(record.batch),
            planned=manifest.planned_trials,
        )
        if record.state in ("running", "queued")
        else None
    )
    base = batch_row(record)
    summary = BatchSummary(
        **dict(base),
        trigger=record.trigger,
        schedule_name=None if schedule is None else schedule.name,
        app_commit=manifest.app_commit,
        models={
            "assistant": None
            if manifest.assistant_models is None
            else models_label(manifest.assistant_models),
            "sim": manifest.sim_model,
            "judge": manifest.judge_model,
        },
        numbers=_numbers(request, record, rows) if rows else None,
        change=(
            None
            if change is None
            else ChangeSummary(
                against=change.base,
                tiers=change.tiers,
                recovered=sum(f.change == "recovered" for f in change.flips),
                now_failing=sum(f.change == "now_failing" for f in change.flips),
            )
        ),
        progress=progress,
    )
    return summary, change


def summarize(request: Request, record: BatchRecord) -> BatchSummary:
    return _build(request, record)[0]


@router.get("/api/batches")
async def list_batches(
    request: Request,
    schedule_id: int | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[BatchSummary]:
    records = request.app.state.batches.batch_rows(schedule_id, limit)
    return [summarize(request, r) for r in records]


@router.get("/api/batches/{batch}")
async def get_batch(request: Request, batch: str) -> BatchDetail:
    summary, change = _build(request, record_of(request, batch))
    return BatchDetail(**dict(summary), flips=[] if change is None else change.flips)


def _reason(result: str, expected: str, observed: str) -> str | None:
    if result in ("fail", "unknown"):
        return f"expected {expected}, observed {observed}"
    return None


@router.get("/api/batches/{batch}/trials")
async def batch_trials(request: Request, batch: str) -> list[TrialView]:
    record_of(request, batch)
    return [
        TrialView(
            interview=row.interview,
            case_name=row.case_name,
            kind=row.kind,
            tier=row.tier,
            trial_index=row.trial_index,
            status=row.status,
            passed=row.passed,
            reused=row.reused,
            session_id=row.session_id,
            expectations=[
                ExpectationView(
                    name=e.name,
                    expected=e.expected,
                    observed=e.observed,
                    result=e.result,
                    reason=_reason(e.result, e.expected, e.observed),
                )
                for e in row.expectations
            ],
            turns=row.turns_used,
            cost_eur=row.cost_eur,
        )
        for row in trial_rows(request.app.state.batches, batch)
    ]


@router.get("/api/batches/{batch}/compare")
async def compare_batches(request: Request, batch: str, against: str) -> BatchChange:
    head = record_of(request, batch)
    base = record_of(request, against)
    store = request.app.state.batches
    return results.compare(
        base.batch,
        trial_rows(store, base.batch),
        head.batch,
        trial_rows(store, head.batch),
    )
