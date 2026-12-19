"""Maps between the eval models and the store's plain records."""

from __future__ import annotations

import json
from datetime import datetime  # noqa: TC003 - pydantic needs it for the field below
from typing import TYPE_CHECKING, Any
from uuid import UUID

from pydantic import BaseModel, Field, TypeAdapter

from console.client import AppCost, TokenTotals
from console.evals.branching import BranchNode, BranchStep, case_name
from console.evals.outcome import (
    ExpectationResult,
    Metrics,
    Outcome,
    RunRecord,
    Stage,
    Status,
    StudySnapshot,
)
from console.evals.personas import Kind, Tier
from console.evals.pins import models_label, parse_models_label
from console.evals.pricing import CostParts
from console.evals.sim import Closure
from console.store.batches import OutcomeRecord

if TYPE_CHECKING:
    from console.evals.report import BatchManifest
    from console.store.batches import BatchStore, TrialRecord


_STEPS = TypeAdapter(list[BranchStep])
_EXPECTATIONS = TypeAdapter(list[ExpectationResult])
_RUNS = TypeAdapter(list[RunRecord])
_CHECKS = TypeAdapter(dict[Stage, StudySnapshot | None])
_REPORT_IDS = TypeAdapter(list[str])
_KIND = TypeAdapter(Kind)
_TIER = TypeAdapter(Tier)
_STATUS = TypeAdapter(Status)
_CLOSURE = TypeAdapter(Closure)


def _dump[T](adapter: TypeAdapter[T], value: T) -> str:
    return adapter.dump_json(value).decode()


class TrialRow(BaseModel):
    """One interview of a batch with the trial and outcome it points at.

    A reused interview carries the original trial's results and `reused=True`;
    its `interview` is its own name in this batch and `origin_batch` the batch
    the trial was run in.
    """

    batch: str
    interview: str
    case_name: str
    kind: str
    tier: str
    trial_index: int
    trial_id: str
    trial_key: str | None
    origin_batch: str
    recorded_at: datetime
    # The answers a branch leaf took, empty for an unbranched interview.
    branch_path: list[BranchStep] = Field(default_factory=list)
    status: str
    passed: bool | None
    turns_used: int = 0
    expectations: list[ExpectationResult] = Field(default_factory=list)
    reused: bool = False
    cost_eur: float | None = None
    tokens: TokenTotals = Field(default_factory=TokenTotals)
    sim_tokens: TokenTotals = Field(default_factory=TokenTotals)
    judge_tokens: TokenTotals = Field(default_factory=TokenTotals)
    cost_parts: CostParts | None = None
    judges: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    session_id: str | None = None
    project_id: str | None = None


def trial_row(record: TrialRecord) -> TrialRow:
    """Return the typed view of a stored trial."""
    return TrialRow(
        batch=record.batch,
        interview=record.interview,
        case_name=record.case_name,
        kind=record.kind,
        tier=record.tier,
        trial_index=record.trial_index,
        trial_id=record.trial_id,
        trial_key=record.trial_key,
        origin_batch=record.origin_batch,
        recorded_at=record.recorded_at,
        branch_path=(
            [BranchStep.model_validate(item) for item in json.loads(record.branch_path)]
            if record.branch_path
            else []
        ),
        status=record.status,
        passed=record.passed,
        turns_used=record.turns_used,
        expectations=[
            ExpectationResult.model_validate(item)
            for item in json.loads(record.expectations)
        ],
        reused=record.reused,
        cost_eur=record.cost_eur,
        tokens=TokenTotals.model_validate_json(record.tokens),
        sim_tokens=TokenTotals.model_validate_json(record.sim_tokens),
        judge_tokens=TokenTotals.model_validate_json(record.judge_tokens),
        cost_parts=(
            CostParts.model_validate_json(record.cost_parts)
            if record.cost_parts
            else None
        ),
        judges=json.loads(record.judges),
        error=record.error,
        session_id=record.session_id,
        project_id=record.project_id,
    )


def outcome_to_record(
    outcome: Outcome,
    trial_key: str | None,
    trial_index: int,
    *,
    judges: dict[str, Any] | None = None,
    cost_eur: float | None = None,
    judge_tokens: TokenTotals | None = None,
    cost_parts: CostParts | None = None,
) -> OutcomeRecord:
    """Return the store's record of one finished interview."""
    return OutcomeRecord(
        interview=outcome.name,
        case_name=case_name(outcome.key, outcome.branch_path),
        kind=outcome.kind,
        tier=outcome.tier,
        trial_key=trial_key,
        trial_index=trial_index,
        branch_path=_dump(_STEPS, outcome.branch_path) if outcome.branch_path else None,
        key=outcome.key,
        topic=outcome.topic,
        country=outcome.country,
        seeded=outcome.seeded,
        assistant_models=(
            models_label(outcome.assistant_models) if outcome.assistant_models else None
        ),
        session_id=str(outcome.session_id) if outcome.session_id else None,
        project_id=str(outcome.project_id) if outcome.project_id else None,
        report_ids=_dump(_REPORT_IDS, outcome.report_ids),
        status=outcome.status,
        passed=outcome.passed,
        expectations=_dump(_EXPECTATIONS, outcome.expectations),
        error=outcome.error,
        turns_used=outcome.turns_used,
        bundle_produced=outcome.bundle_produced,
        runs=_dump(_RUNS, outcome.runs),
        run_dispatched=outcome.run_dispatched,
        charts=outcome.charts,
        checks=_dump(_CHECKS, outcome.checks),
        closure=outcome.closure,
        post_result_turns=outcome.post_result_turns,
        wall_seconds=outcome.wall_seconds,
        tokens=outcome.tokens.model_dump_json(),
        sim_tokens=outcome.sim_tokens.model_dump_json(),
        assistant_cost=(
            outcome.assistant_cost.model_dump_json() if outcome.assistant_cost else None
        ),
        judge_tokens=(judge_tokens or outcome.judge_tokens).model_dump_json(),
        metrics=outcome.metrics.model_dump_json() if outcome.metrics else None,
        judges=json.dumps(judges or {}),
        cost_parts=cost_parts.model_dump_json() if cost_parts else None,
        cost_eur=cost_eur,
    )


def record_to_outcome(record: TrialRecord) -> Outcome:
    """Return the outcome a stored interview recorded."""
    return Outcome(
        name=record.interview,
        batch=record.batch,
        kind=_KIND.validate_python(record.kind),
        tier=_TIER.validate_python(record.tier),
        trial_key=record.trial_key,
        trial_index=record.trial_index,
        key=record.key,
        topic=record.topic,
        country=record.country,
        seeded=record.seeded,
        assistant_models=parse_models_label(record.assistant_models) or None,
        session_id=UUID(record.session_id) if record.session_id else None,
        project_id=UUID(record.project_id) if record.project_id else None,
        report_ids=_REPORT_IDS.validate_json(record.report_ids),
        status=_STATUS.validate_python(record.status),
        passed=record.passed,
        expectations=_EXPECTATIONS.validate_json(record.expectations),
        error=record.error,
        turns_used=record.turns_used,
        bundle_produced=record.bundle_produced,
        runs=_RUNS.validate_json(record.runs),
        run_dispatched=record.run_dispatched,
        charts=record.charts,
        checks=_CHECKS.validate_json(record.checks),
        closure=_CLOSURE.validate_python(record.closure),
        post_result_turns=record.post_result_turns,
        wall_seconds=record.wall_seconds,
        tokens=TokenTotals.model_validate_json(record.tokens),
        sim_tokens=TokenTotals.model_validate_json(record.sim_tokens),
        assistant_cost=(
            AppCost.model_validate_json(record.assistant_cost)
            if record.assistant_cost
            else None
        ),
        judge_tokens=TokenTotals.model_validate_json(record.judge_tokens),
        metrics=(
            Metrics.model_validate_json(record.metrics) if record.metrics else None
        ),
        branch_path=_STEPS.validate_json(record.branch_path)
        if record.branch_path
        else [],
    )


def tree_from_json(text: str) -> BranchNode:
    return BranchNode.model_validate_json(text)


def start_batch(store: BatchStore, manifest: BatchManifest) -> None:
    store.start_batch(
        manifest.batch,
        manifest.model_dump_json(),
        manifest.started_at,
        aa=manifest.aa,
    )


def record(
    store: BatchStore,
    batch: str,
    outcome: Outcome,
    trial_key: str | None,
    trial_index: int,
    *,
    at: datetime | None = None,
    **extras: Any,
) -> str:
    return store.record(
        batch, outcome_to_record(outcome, trial_key, trial_index, **extras), at=at
    )


def trial_rows(store: BatchStore, batch: str) -> list[TrialRow]:
    return [trial_row(r) for r in store.rows(batch)]


def record_tree(
    store: BatchStore, batch: str, case: str, index: int, tree: BranchNode
) -> None:
    store.record_tree(batch, case, index, tree.model_dump_json())


def stored_trees(store: BatchStore, batch: str) -> list[tuple[str, int, BranchNode]]:
    return [(c, i, tree_from_json(t)) for c, i, t in store.trees(batch)]
