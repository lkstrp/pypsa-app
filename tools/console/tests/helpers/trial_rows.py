"""Builders of `BatchManifest` and `TrialRow` for the pure digest and results tests."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from console.client import TokenTotals
from console.evals.outcome import ExpectationResult
from console.evals.pricing import CostParts
from console.evals.records import TrialRow
from console.evals.report import BatchManifest

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def batch_manifest(batch: str = "b1", **extra: Any) -> BatchManifest:
    return BatchManifest(
        batch=batch,
        started_at=T0,
        app_commit="abc123",
        assistant_models={"chat": "asst-1"},
        sim_model="sim-1",
        judge_model="judge-1",
        console_version="tb-1",
        **extra,
    )


def trial_row(
    case: str,
    index: int = 0,
    *,
    batch: str = "b1",
    passed: bool | None = True,
    status: str = "complete",
    tier: str = "capability",
    failed: tuple[str, ...] = (),
    cost: float | None = None,
    reused: bool = False,
    error: str | None = None,
    tokens: TokenTotals | None = None,
    turns: int = 0,
    at: datetime = T0,
    unpriced: list[str] | None = None,
) -> TrialRow:
    """One row, `failed` naming its failed expectations, `unpriced` its cost parts."""
    return TrialRow(
        batch=batch,
        interview=f"{case}-{index}",
        case_name=case,
        kind="study",
        tier=tier,
        trial_index=index,
        trial_id=f"{case}-{index}",
        trial_key=None,
        origin_batch=batch,
        recorded_at=at,
        status=status,
        passed=passed,
        expectations=[
            ExpectationResult(name=n, expected="x", observed="y", result="fail")
            for n in failed
        ],
        reused=reused,
        cost_eur=cost,
        error=error,
        tokens=tokens or TokenTotals(),
        turns_used=turns,
        cost_parts=None if unpriced is None else CostParts(unpriced=unpriced),
    )
