"""Verdict numbers of finished batches.

Tier rates, spend, cache stats, flips between batches and a case's history, as
pure functions on `TrialRow` lists.
"""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 - pydantic needs it for the field below
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

from console.client import TokenTotals
from console.evals import digest
from console.evals.digest import (
    AASplit,
    TierNumbers,
    by_case,
    tier_numbers,
    unpriced,
)
from console.evals.gate import GateResult, counted
from console.evals.records import TrialRow  # noqa: TC001 - pydantic field type

if TYPE_CHECKING:
    from console.evals.report import BatchManifest


class CacheStats(BaseModel):
    input_tokens: int
    cache_read_tokens: int
    cache_hit_rate: float | None
    cost_per_turn: float | None


class Spend(BaseModel):
    tokens: TokenTotals
    sim_tokens: TokenTotals
    judge_tokens: TokenTotals
    cost_eur: float | None
    unpriced: list[str]
    turns: int
    cache: CacheStats


class BatchNumbers(BaseModel):
    tiers: list[TierNumbers]
    gate: GateResult
    aa: AASplit | None
    spend: Spend


class Flip(BaseModel):
    case_name: str
    tier: str
    change: Literal["recovered", "now_failing"]
    before_passed: int
    before_counted: int
    after_passed: int
    after_counted: int


class TierDelta(BaseModel):
    tier: str
    before: float | None
    after: float | None
    diff: float | None


class BatchChange(BaseModel):
    base: str
    head: str
    tiers: list[TierDelta]
    flips: list[Flip]


class CaseBatch(BaseModel):
    batch: str
    recorded_at: datetime
    passed: int
    counted: int
    trials: list[TrialRow] = Field(default_factory=list)


def cache_stats(tokens: TokenTotals, turns: int, cost_eur: float | None) -> CacheStats:
    """`input` includes the cache tokens, so the hit rate is read over input."""
    return CacheStats(
        input_tokens=tokens.input,
        cache_read_tokens=tokens.cache_read,
        cache_hit_rate=tokens.cache_read / tokens.input if tokens.input else None,
        cost_per_turn=cost_eur / turns if cost_eur is not None and turns else None,
    )


def batch_spend(manifest: BatchManifest, rows: list[TrialRow]) -> Spend:
    """Return what the batch itself spent.

    A reused row's cost was paid by its origin batch.
    """
    spent = [r for r in rows if not r.reused]
    costs = [r.cost_eur for r in spent if r.cost_eur is not None]
    cost = sum(costs) if costs else None
    tokens = sum((r.tokens for r in spent), TokenTotals())
    turns = sum(r.turns_used for r in spent)
    return Spend(
        tokens=tokens,
        sim_tokens=sum((r.sim_tokens for r in spent), TokenTotals()),
        judge_tokens=sum((r.judge_tokens for r in spent), TokenTotals()),
        cost_eur=cost,
        unpriced=unpriced(manifest, rows),
        turns=turns,
        cache=cache_stats(tokens, turns, cost),
    )


def batch_numbers(
    manifest: BatchManifest, rows: list[TrialRow], gate: GateResult
) -> BatchNumbers:
    seed = digest.seed_of(manifest)
    return BatchNumbers(
        tiers=[
            tier_numbers(tier, [r for r in rows if r.tier == tier], seed)
            for tier in sorted({r.tier for r in rows})
        ],
        gate=gate,
        aa=digest.aa_split(rows, seed) if manifest.aa else None,
        spend=batch_spend(manifest, rows),
    )


def case_verdicts(rows: list[TrialRow]) -> dict[str, bool]:
    """Per case, whether every counted trial passed, skipping cases with none."""
    verdicts: dict[str, bool] = {}
    for name, group in by_case(rows).items():
        outcomes = [bool(r.passed) for r in group if counted(r)]
        if outcomes:
            verdicts[name] = all(outcomes)
    return verdicts


def _tally(rows: list[TrialRow]) -> tuple[int, int]:
    counted_rows = [r for r in rows if counted(r)]
    return sum(bool(r.passed) for r in counted_rows), len(counted_rows)


def _rates(rows: list[TrialRow]) -> dict[str, float | None]:
    """Return the counted pass rate per tier, straight from the tally."""
    rates: dict[str, float | None] = {}
    for tier in {r.tier for r in rows}:
        passed, n_counted = _tally([r for r in rows if r.tier == tier])
        rates[tier] = passed / n_counted if n_counted else None
    return rates


def compare(
    base: str, base_rows: list[TrialRow], head: str, head_rows: list[TrialRow]
) -> BatchChange:
    """Pass-rate change per tier and the cases whose verdict flipped."""
    before, after = _rates(base_rows), _rates(head_rows)
    deltas = []
    for tier in sorted(before.keys() | after.keys()):
        b, a = before.get(tier), after.get(tier)
        deltas.append(
            TierDelta(
                tier=tier,
                before=b,
                after=a,
                diff=None if a is None or b is None else a - b,
            )
        )
    old, new = case_verdicts(base_rows), case_verdicts(head_rows)
    tiers = {r.case_name: r.tier for r in [*base_rows, *head_rows]}
    flips = []
    for name in sorted(old.keys() & new.keys(), key=lambda n: (tiers[n], n)):
        if old[name] == new[name]:
            continue
        b_passed, b_counted = _tally([r for r in base_rows if r.case_name == name])
        a_passed, a_counted = _tally([r for r in head_rows if r.case_name == name])
        flips.append(
            Flip(
                case_name=name,
                tier=tiers[name],
                change="recovered" if new[name] else "now_failing",
                before_passed=b_passed,
                before_counted=b_counted,
                after_passed=a_passed,
                after_counted=a_counted,
            )
        )
    return BatchChange(base=base, head=head, tiers=deltas, flips=flips)


def case_history(rows: list[TrialRow]) -> list[CaseBatch]:
    """One entry per batch the case's rows belong to, in row order.

    The rows come newest batch first from the store. A reused trial keeps its
    origin's `recorded_at`, so sorting on it would misplace reuse batches.
    """
    batches: dict[str, list[TrialRow]] = {}
    for row in rows:
        batches.setdefault(row.batch, []).append(row)
    history = []
    for batch, group in batches.items():
        passed, n_counted = _tally(group)
        history.append(
            CaseBatch(
                batch=batch,
                recorded_at=max(r.recorded_at for r in group),
                passed=passed,
                counted=n_counted,
                trials=group,
            )
        )
    return history
