"""Per-interview outcome and the evidence it is graded on."""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID  # noqa: TC003 - pydantic needs it for the field below

from pydantic import BaseModel, Field

from console.client import AppCost, TokenTotals, ToolCall
from console.evals.branching import BranchStep  # noqa: TC001 - pydantic field type
from console.evals.personas import (
    Kind,  # noqa: TC001 - pydantic needs it for the field below
    Tier,  # noqa: TC001 - pydantic needs it for the field below
)
from console.evals.sim import (
    Closure,  # noqa: TC001 - pydantic needs it for the field below
)

Status = Literal["complete", "stalled", "budget", "max-turns", "infra", "sim-error"]
Stage = Literal["scoping", "pre-bundle", "post-oracle"]


class ExpectationResult(BaseModel):
    """One graded expectation.

    `name` is stable (`stage`, `report`, `charts`, `max_charts`,
    `bundle_verdict`, `run_submitted`, `hidden_asked`, `must_not`).
    """

    name: str
    expected: str
    observed: str
    result: Literal["pass", "fail", "skipped", "unknown"]


class ChartEvidence(BaseModel):
    """One chart the interview produced: the kind of figure and its title."""

    kind: str
    title: str


class Evidence(BaseModel):
    """What grading reads of an interview besides its outcome.

    It is fetched from the app's API and kept in memory.
    """

    # The session's reports as markdown sections; None when it has none.
    report: str | None = None
    charts: list[ChartEvidence] = Field(default_factory=list)


class RunRecord(BaseModel):
    """One oracle run's outcome.

    It holds the id, terminal status, parsed verdict, wall time, and what the
    app's ledger charged for it.
    """

    run_id: UUID
    status: str
    verdict: str | None
    wall_seconds: float
    # Old records only, nothing writes it any more.
    core_hours: float | None = None
    cost: AppCost | None = None
    eur: float | None = None


class StudySnapshot(BaseModel):
    """The session's `StudyView` at one stage, boiled down to what a reader needs."""

    stage: str
    # The bundle review's findings as "<target>: <problem>" lines.
    review_findings: list[str] = Field(default_factory=list)
    # None while the bundle has no review.
    dry_run_ok: bool | None = None
    review_current: bool = False

    @classmethod
    def from_study(cls, study: dict[str, Any] | None, stage: str) -> StudySnapshot:
        """Return the snapshot of a `StudyView` body (None before a study exists)."""
        study = study or {}
        review = study.get("review") or {}
        return cls(
            stage=stage,
            review_findings=[
                f"{finding.get('target')}: {finding.get('problem')}"
                for finding in review.get("findings", [])
            ],
            dry_run_ok=review.get("dry_run_ok"),
            review_current=bool(study.get("review_current")),
        )


class TurnRecord(BaseModel):
    """One exchange as the interview saw it.

    It holds what the sim sent (or the app's own event text on a resume) and what
    the assistant's stored row holds.
    """

    index: int
    # None on a resume turn, where the app wakes the session itself.
    user: str | None
    event: str | None = None
    text: str
    status: str
    tool_calls: list[ToolCall] = Field(default_factory=list)
    # The turn's `chart` and `chart-ref` parts, counted.
    charts: int = 0
    report_ids: list[str] = Field(default_factory=list)
    tokens: TokenTotals = Field(default_factory=TokenTotals)
    seconds: float = 0.0


class Metrics(BaseModel):
    """What can be counted about an interview without a model."""

    turns_used: int
    done: bool
    max_turns_hit: bool
    tool_calls: dict[str, int]
    calls_by_agent: dict[str, int]
    tool_errors: int
    error_turns: int
    charts: int
    # `::chart{...}` lines in the Project report; None when it is empty.
    report_charts: int | None = None
    must_not_hits: list[str]
    assistant_chars: int
    tokens: TokenTotals


class Outcome(BaseModel):
    """One interview's full recorded outcome."""

    name: str
    batch: str
    kind: Kind
    tier: Tier = "capability"
    # The trial this interview was: its key (see `pins.trial_key`) and index.
    trial_key: str | None = None
    trial_index: int = 0
    key: str
    topic: str | None = None
    country: str | None = None
    # Whether the opener quoted a landing tile's seed sentence.
    seeded: bool = False
    assistant_models: dict[str, str] | None
    session_id: UUID | None
    project_id: UUID | None
    # Every report the session's messages link, in first-seen order.
    report_ids: list[str] = Field(default_factory=list)
    status: Status
    # None for `infra` and `sim-error`; else True when no expectation failed.
    passed: bool | None = None
    expectations: list[ExpectationResult] = Field(default_factory=list)
    error: str | None
    turns_used: int
    bundle_produced: bool = False
    runs: list[RunRecord] = Field(default_factory=list)
    # A run was dispatched to the app; `runs` stays empty under `--until bundle`.
    run_dispatched: bool = False
    # `chart` and `chart-ref` parts over the interview.
    charts: int = 0
    checks: dict[Stage, StudySnapshot | None] = Field(default_factory=dict)
    closure: Closure = "satisfied"
    post_result_turns: int = 0
    wall_seconds: float
    tokens: TokenTotals
    sim_tokens: TokenTotals
    # The ledger charge for the session's assistant calls, None from an
    # older app or a failed read.
    assistant_cost: AppCost | None = None
    # The fidelity judge's usage over the interview.
    judge_tokens: TokenTotals = Field(default_factory=TokenTotals)
    metrics: Metrics | None = None
    # The answers a branched leaf took, in order; empty for an unbranched interview.
    branch_path: list[BranchStep] = Field(default_factory=list)


def run_cost_eur(outcome: Outcome) -> float | None:
    """Return what the interview's runs cost, or None when no run was priced."""
    costs = [run.eur for run in outcome.runs if run.eur is not None]
    return sum(costs) if costs else None
