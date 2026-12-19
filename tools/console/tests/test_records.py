"""Every `Outcome` field has a home in the store, and comes back equal."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest

from console.client import AppCost, TokenTotals
from console.evals.branching import BranchStep
from console.evals.outcome import (
    ExpectationResult,
    Metrics,
    Outcome,
    RunRecord,
    StudySnapshot,
)
from console.evals.personas import BranchAnswer
from console.evals.records import (
    record,
    record_to_outcome,
    start_batch,
)
from console.evals.report import BatchManifest
from console.store.batches import BatchStore
from console.store.db import open_db

if TYPE_CHECKING:
    from collections.abc import Iterator

AT = datetime(2026, 1, 10, 12, 0, tzinfo=UTC)


@pytest.fixture
def store() -> Iterator[BatchStore]:
    db = open_db(Path(":memory:"))
    yield BatchStore(db)
    db.close()


def _full_outcome() -> Outcome:
    fields: dict[str, Any] = {
        "name": "b1-case-t2",
        "batch": "b1",
        "kind": "study",
        "tier": "regression",
        "trial_key": "key-1",
        "trial_index": 2,
        "key": "case",
        "topic": "wind",
        "country": "FR",
        "seeded": True,
        "assistant_models": {"chat": "model-a"},
        "session_id": uuid4(),
        "project_id": uuid4(),
        "report_ids": ["r1", "r2"],
        "status": "stalled",
        "passed": False,
        "expectations": [
            ExpectationResult(
                name="stage", expected="results", observed="run", result="fail"
            )
        ],
        "error": "boom",
        "turns_used": 7,
        "bundle_produced": True,
        "runs": [
            RunRecord(
                run_id=uuid4(),
                status="done",
                verdict="pass",
                wall_seconds=4.5,
                core_hours=1.5,
                cost=AppCost(amount=2_000_000, currency="EUR", unpriced=["gpu"]),
                eur=2.0,
            )
        ],
        "run_dispatched": True,
        "charts": 3,
        "checks": {
            "scoping": None,
            "pre-bundle": StudySnapshot(
                stage="pre-bundle",
                review_findings=["a: b"],
                dry_run_ok=False,
                review_current=True,
            ),
        },
        "closure": "rerun-compare",
        "post_result_turns": 2,
        "wall_seconds": 12.25,
        "tokens": TokenTotals(input=10, output=5, cache_read=3, cache_write=1),
        "sim_tokens": TokenTotals(input=4, output=2),
        "assistant_cost": AppCost(amount=1_500_000, currency="EUR", unpriced=[]),
        "judge_tokens": TokenTotals(input=8, output=1),
        "metrics": Metrics(
            turns_used=7,
            done=False,
            max_turns_hit=True,
            tool_calls={"t": 2},
            calls_by_agent={"bob": 2},
            tool_errors=1,
            error_turns=1,
            charts=3,
            report_charts=2,
            must_not_hits=["x"],
            assistant_chars=99,
            tokens=TokenTotals(input=1, output=1),
        ),
        "branch_path": [
            BranchStep(point="plan", answer=BranchAnswer(value="yes", id="y"))
        ],
    }
    assert set(fields) == set(Outcome.model_fields), "give every field a value"
    return Outcome(**fields)


def test_every_outcome_field_survives_the_store(store: BatchStore) -> None:
    outcome = _full_outcome()
    start_batch(store, BatchManifest(batch="b1", started_at=AT))
    record(store, "b1", outcome, outcome.trial_key, outcome.trial_index, at=AT)
    [stored] = store.rows("b1")
    assert record_to_outcome(stored) == outcome
