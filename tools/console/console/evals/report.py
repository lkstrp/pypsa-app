"""The batch manifest: what ran, against which build, with which models."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field

from console.store.schedules import (
    ModelPrice,  # noqa: TC001 - pydantic needs it for the field below
)


class CommitDrift(BaseModel):
    """The app commit moved mid-batch: the one pinned and the one seen."""

    pinned: str
    seen: str


class BatchManifest(BaseModel):
    """What a batch ran, against which build, with which models."""

    batch: str
    started_at: datetime
    finished_at: datetime | None = None
    args: dict[str, Any] = Field(default_factory=dict)
    kinds: list[str] = Field(default_factory=list)
    workers: int = 1
    study_workers: int = 1
    until: str = "bundle"
    aa: bool = False
    token_cap: int | None = None
    eur_cap: float | None = None
    currency: str | None = None
    sim_model: str | None = None
    app_commit: str | None = None
    assistant_models: dict[str, str] | None = None
    judge_model: str | None = None
    console_version: str | None = None
    prices: dict[str, ModelPrice] = Field(default_factory=dict)
    commit_drift: CommitDrift | None = None
    # Trunk interviews only, so branch leaves can push the recorded count past it.
    planned_trials: int | None = None
    gate_k: int | None = None
    gate_threshold: float | None = None


def now() -> datetime:
    return datetime.now(UTC)
