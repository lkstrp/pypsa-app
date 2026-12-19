"""Tests for Outcome."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from console.client import TokenTotals
from console.evals.outcome import (
    Outcome,
    RunRecord,
    Status,
    StudySnapshot,
    run_cost_eur,
)


def _outcome(**overrides: Any) -> Outcome:
    defaults: dict[str, Any] = {
        "name": "batch-topic-fr",
        "batch": "batch",
        "kind": "study",
        "key": "topic",
        "topic": "topic",
        "country": "FR",
        "assistant_models": None,
        "session_id": uuid4(),
        "project_id": uuid4(),
        "status": "complete",
        "error": None,
        "turns_used": 3,
        "bundle_produced": True,
        "runs": [
            RunRecord(
                run_id=uuid4(), status="complete", verdict="pass", wall_seconds=1.5
            )
        ],
        "charts": 1,
        "checks": {
            "scoping": StudySnapshot(stage="x"),
            "pre-bundle": StudySnapshot(stage="x"),
            "post-oracle": StudySnapshot(stage="x"),
        },
        "closure": "satisfied",
        "post_result_turns": 1,
        "wall_seconds": 12.3,
        "tokens": TokenTotals(input=100, output=50),
        "sim_tokens": TokenTotals(input=10, output=5),
    }
    defaults.update(overrides)
    return Outcome.model_validate(defaults)


def test_status_literal_covers_all_five_values() -> None:
    values: tuple[Status, ...] = ("complete", "stalled", "budget", "max-turns", "infra")
    for value in values:
        _outcome(status=value)


# ── run_cost_eur ──────────────────────────────────────────────────────────────


def _priced(eur: float | None) -> RunRecord:
    return RunRecord(
        run_id=uuid4(), status="complete", verdict="pass", wall_seconds=1.0, eur=eur
    )


def test_run_cost_eur_sums_the_priced_runs() -> None:
    outcome = _outcome(runs=[_priced(1.5), _priced(None), _priced(2.0)])
    assert run_cost_eur(outcome) == 3.5


def test_run_cost_eur_is_none_without_a_priced_run() -> None:
    assert run_cost_eur(_outcome(runs=[_priced(None)])) is None
    assert run_cost_eur(_outcome(runs=[])) is None
