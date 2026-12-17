"""Response shapes of the results routes."""

from __future__ import annotations

from datetime import datetime  # noqa: TC003
from typing import Any, Literal

from pydantic import BaseModel, Field

from console.api.schemas import BatchBranches, BatchRow
from console.evals.results import (  # noqa: TC001
    BatchNumbers,
    CaseBatch,
    Flip,
    TierDelta,
)


class ChangeSummary(BaseModel):
    against: str
    tiers: list[TierDelta]
    recovered: int
    now_failing: int


class Progress(BaseModel):
    recorded: int
    planned: int | None


class BatchSummary(BatchRow):
    trigger: Literal["schedule", "manual"]
    schedule_name: str | None
    app_commit: str | None
    models: dict[str, str | None]
    numbers: BatchNumbers | None
    change: ChangeSummary | None
    progress: Progress | None


class BatchDetail(BatchSummary):
    flips: list[Flip]


class ExpectationView(BaseModel):
    name: str
    expected: str
    observed: str
    result: str
    reason: str | None


class TrialView(BaseModel):
    interview: str
    case_name: str
    kind: str
    tier: str
    trial_index: int
    status: str
    passed: bool | None
    reused: bool
    session_id: str | None
    expectations: list[ExpectationView]
    turns: int
    cost_eur: float | None


class CaseTree(BaseModel):
    batch: str
    trees: list[BatchBranches]


class CaseView(BaseModel):
    key: str
    name: str | None
    kind: str | None
    tier: str | None
    opener: str | None
    expect: dict[str, Any] = Field(default_factory=dict)
    must_not: list[str] = Field(default_factory=list)
    history: list[CaseBatch]
    tree: CaseTree | None


class TierLatest(BaseModel):
    tier: str
    batch: BatchSummary


class SourceHealth(BaseModel):
    source: str
    last_span_at: datetime


class Overview(BaseModel):
    tiers: list[TierLatest]
    active: list[BatchSummary]
    new_reports: int
    unlabelled_reviews: int | None
    sources: list[SourceHealth]
