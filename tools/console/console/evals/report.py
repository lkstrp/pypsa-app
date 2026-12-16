"""The batch manifest: what ran, against which build, with which models."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from console.evals.pricing import (
    ModelPrice,  # noqa: TC001 - pydantic needs it for the field below
)

if TYPE_CHECKING:
    from pathlib import Path

_MANIFEST = "manifest.json"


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
    assistant_model: str | None = None
    judge_model: str | None = None
    console_version: str | None = None
    prices: dict[str, ModelPrice] = Field(default_factory=dict)
    commit_drift: CommitDrift | None = None


def now() -> datetime:
    return datetime.now(UTC)


def write_manifest(batch_dir: Path, manifest: BatchManifest) -> None:
    (batch_dir / _MANIFEST).write_text(manifest.model_dump_json(indent=2) + "\n")
