"""The batch driver: draws the trials, runs the interviews, grades and records them."""

from __future__ import annotations

import asyncio
import random
import sys
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import httpx
from pydantic import TypeAdapter

from console.client import AppClient, AppError, TokenTotals
from console.evals.branch_driver import run_tree
from console.evals.branching import leaf_expect
from console.evals.budget import Budget
from console.evals.caps import BatchCaps
from console.evals.chat import ChatInterview
from console.evals.fidelity import Fidelity, FidelityJudge
from console.evals.grading import grade, observe, passed
from console.evals.interview import Interview
from console.evals.metrics import compute_metrics
from console.evals.outcome import (
    Outcome,
    Status,
)
from console.evals.personas import (
    draw_variant,
)
from console.evals.pins import Pins, commit_from_version, resolve_pins, trial_key
from console.evals.pricing import price_outcome
from console.evals.records import (
    TrialRow,
    record,
    record_tree,
    start_batch,
    trial_row,
)
from console.evals.report import (
    BatchManifest,
    CommitDrift,
)
from console.evals.sim import SimUser
from console.llm import sim_config
from console.store.batches import BatchStore, BatchTotals
from console.store.db import open_db
from console.store.schedules import ModelPrice, ScheduleStore, Settings

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    import pydantic_ai.models

    from console.config import ConsoleConfig
    from console.evals.base import BaseInterview
    from console.evals.branching import BranchStep
    from console.evals.interview import SharedSpend, Until
    from console.evals.personas import Persona

_BATCH_FORMAT = "%Y%m%d-%H%M%S"
_CONFIG_ERROR = 2


_STATUS = TypeAdapter(Status)


@dataclass
class _DriftWatch:
    """The app commit read at pin time and, once seen, the commit it moved to."""

    pinned: str | None = None
    drift: CommitDrift | None = None


@dataclass(frozen=True)
class Plan:
    """One batch's fixed run settings."""

    batch: str
    until: Until
    workers: int
    study_workers: int
    # Draws per study persona that carries `variants`.
    variants: int = 1
    # None keeps no ledger.
    cap_eur: float | None = None
    # Where each interview is recorded; None records nothing.
    store: BatchStore | None = None
    # With `reuse`: a trial recorded at or after this is not run again.
    reuse_since: datetime | None = None
    # EUR per million tokens by model, read from the console store at batch start.
    prices: dict[str, ModelPrice] = field(default_factory=dict)
    # Shared by every interview.
    caps: BatchCaps = field(default_factory=lambda: BatchCaps(None, None))
    # Shared by every interview.
    watch: _DriftWatch = field(default_factory=_DriftWatch)


@dataclass(frozen=True)
class _Trial:
    """One run of a persona.

    It holds the drawn persona, which repeat it is and the key it is recorded
    under.
    """

    persona: Persona
    index: int
    key: str
    # "" for a single trial, else `-t<index>`.
    suffix: str


def _trials(chosen: list[Persona], pins: Pins, n: int) -> list[_Trial]:
    """Every persona `n` times."""
    return [
        _Trial(
            cand,
            index,
            trial_key(cand, pins, index),
            f"-t{index}" if n > 1 else "",
        )
        for cand in chosen
        for index in range(n)
    ]


def interview_name(batch: str, cand: Persona, suffix: str = "") -> str:
    """Match BaseInterview's own name formula.

    It is needed to seed its rng before the instance exists.
    """
    return f"{batch}-{cand.name}{suffix}"


def _make_logger(name: str) -> Callable[[str], None]:
    """Return a log callback printing `name: msg` to stderr, which the runner tails."""

    def log(msg: str) -> None:
        print(f"{name}: {msg}", file=sys.stderr)  # noqa: T201, the driver's own log channel

    return log


def draw_variants(chosen: list[Persona], seed_prefix: str, n: int) -> list[Persona]:
    """Draw every template `n` times.

    Each draw is its own persona, seeded by the batch, the template's key and the
    draw's index, so a seed replays a night; a persona without `variants` passes
    through once.
    """
    drawn: list[Persona] = []
    for cand in chosen:
        if cand.kind != "study" or cand.variants is None:
            drawn.append(cand)
            continue
        for index in range(n):
            rng = random.Random(f"{seed_prefix}-{cand.key}-variant-{index}")  # noqa: S311, deterministic persona draw, not crypto
            drawn.append(draw_variant(cand, rng))
    return drawn


def _build_interview(
    trial: _Trial,
    client: AppClient,
    sim: SimUser,
    config: ConsoleConfig,
    plan: Plan,
    budget: Budget | None = None,
) -> BaseInterview:
    cand = trial.persona
    name = interview_name(plan.batch, cand, trial.suffix)
    log = _make_logger(name)
    if cand.kind == "study":
        rng = random.Random(f"{plan.batch}-{name}")  # noqa: S311, deterministic persona draw, not crypto
        return Interview(
            cand,
            client,
            sim,
            config,
            batch=plan.batch,
            rng=rng,
            until=plan.until,
            project_id=None,
            log=log,
            budget=budget,
            suffix=trial.suffix,
        )
    return ChatInterview(
        cand,
        client,
        sim,
        config,
        batch=plan.batch,
        project_id=None,
        log=log,
        suffix=trial.suffix,
    )


# Module global so tests can put a scripted model under the fidelity judge.
FIDELITY_MODEL: pydantic_ai.models.Model | None = None


async def _judge_fidelity(interview: BaseInterview, outcome: Outcome) -> Fidelity:
    """Judge the sim user and mark any hit `sim-error`."""
    judge = FidelityJudge(sim_config(interview.config), model=FIDELITY_MODEL)
    fidelity = await judge.judge(interview.persona, interview.turns, outcome.name)
    outcome.judge_tokens += fidelity.usage
    if fidelity.hits:
        outcome.status = "sim-error"
        outcome.error = "sim fidelity: " + ", ".join(fidelity.hits)
    return fidelity


async def _persist(
    interview: BaseInterview, outcome: Outcome, plan: Plan
) -> Fidelity | None:
    """Fetch the interview's evidence, then finish the outcome.

    The outcome gets metrics, the fidelity verdict, grading and the pass flag.

    Returns the fidelity verdicts (None for an `infra` interview).
    """
    evidence = await interview.collect_evidence()
    outcome.metrics = compute_metrics(
        interview.persona,
        interview.turns,
        done=outcome.status == "complete",
        turn_cap=interview.persona.turn_cap(interview.config.max_turns),
        report_markdown=evidence.report,
    )
    fidelity = None
    if outcome.status != "infra" and interview.turns:
        fidelity = await _judge_fidelity(interview, outcome)
        outcome.expectations = grade(
            interview.persona.expect,
            observe(outcome, evidence, fidelity),
            plan.until,
        )
    outcome.tier = interview.persona.tier
    outcome.passed = passed(outcome.status, outcome.expectations)
    return fidelity


def _reused_outcome(trial: _Trial, plan: Plan) -> Outcome | None:
    """Record this trial as a reuse of a recent one and return its outcome.

    Returns None when it has to run.
    """
    if plan.store is None or plan.reuse_since is None:
        return None
    found = plan.store.find_trial(trial.key, plan.reuse_since)
    if found is None:
        return None
    name = interview_name(plan.batch, trial.persona, trial.suffix)
    plan.store.record_reused(plan.batch, name, found)
    return _outcome_of(trial_row(found), name, plan.batch, trial)


def _outcome_of(found: TrialRow, name: str, batch: str, trial: _Trial) -> Outcome:
    """Return the batch-facing outcome of a reused trial: its verdict, no new work."""
    return Outcome(
        name=name,
        batch=batch,
        kind=trial.persona.kind,
        tier=trial.persona.tier,
        trial_key=trial.key,
        trial_index=trial.index,
        key=trial.persona.key,
        assistant_models=None,
        session_id=None,
        project_id=None,
        status=_STATUS.validate_python(found.status),
        passed=found.passed,
        expectations=found.expectations,
        error=None,
        turns_used=0,
        wall_seconds=0.0,
        tokens=TokenTotals(),
        sim_tokens=TokenTotals(),
    )


async def _check_drift(client: AppClient, watch: _DriftWatch) -> None:
    """Record the first commit change seen on the version route.

    A failed read counts as no drift.
    """
    if watch.drift is not None or watch.pinned is None:
        return
    try:
        seen = commit_from_version((await client.version()).get("version"))
    except (AppError, httpx.HTTPError) as exc:
        print(f"app commit check failed (continuing): {exc!r}", file=sys.stderr)  # noqa: T201, the driver's own log channel
        return
    if seen is not None and seen != watch.pinned and watch.drift is None:
        watch.drift = CommitDrift(pinned=watch.pinned, seen=seen)


async def _run_one(
    trial: _Trial,
    client: AppClient,
    sim: SimUser,
    config: ConsoleConfig,
    plan: Plan,
    pins: Pins,
    budget: Budget | None = None,
) -> list[Outcome]:
    """Run one trial.

    A persona with branches yields one outcome per leaf, any other trial exactly
    one.
    """
    branched = trial.persona.kind == "study" and bool(trial.persona.branches)
    reused = None if branched else _reused_outcome(trial, plan)
    if reused is not None:
        return [reused]
    interview = _build_interview(trial, client, sim, config, plan, budget)
    capped = budget is not None and budget.exhausted()
    crossed = plan.caps.crossed()
    await _check_drift(client, plan.watch)
    if plan.watch.drift is not None:
        outcome = interview.skipped("app commit changed")
        outcome.status = "infra"
    elif isinstance(interview, Interview) and capped:
        outcome = interview.skipped("run cost cap reached before the interview")
    elif crossed is not None:
        outcome = interview.skipped(f"{crossed} cap reached before the interview")
    elif branched:
        if not isinstance(interview, Interview):
            msg = f"branched persona {trial.persona.key} built no study Interview"
            raise TypeError(msg)
        return await _run_branches(interview, trial, plan, pins)
    else:
        outcome = await interview.run()
    await _finish(interview, outcome, trial, plan, pins)
    return [outcome]


async def _run_branches(
    trunk: Interview, trial: _Trial, plan: Plan, pins: Pins
) -> list[Outcome]:
    """Drive the trunk and its forks, recording each leaf under its path as it ends."""
    persona = trial.persona
    if persona.branch_budget is None:
        msg = f"branched persona {persona.key} has no branch_budget"
        raise TypeError(msg)
    outcomes: list[Outcome] = []

    async def on_leaf(leaf: Interview, outcome: Outcome) -> None:
        path = outcome.branch_path
        leaf.persona = persona.model_copy(update={"expect": leaf_expect(persona, path)})
        await _finish(leaf, outcome, trial, plan, pins, path, leaf.shared)
        outcomes.append(outcome)

    def stop() -> str | None:
        crossed = plan.caps.crossed()
        return None if crossed is None else f"{crossed} cap reached before the leaf"

    run = await run_tree(
        trunk,
        persona,
        persona.branch_budget,
        on_leaf=on_leaf,
        stop=stop,
        logger=_make_logger,
    )
    if plan.store is not None:
        record_tree(plan.store, plan.batch, persona.key, trial.index, run.tree)
    return outcomes


def _model_drift(seen: dict[str, str], pinned: dict[str, str]) -> str | None:
    """Return a message naming the first node whose model differs, else None."""
    for node in sorted(seen):
        if node in pinned and seen[node] != pinned[node]:
            return (
                f"{node} model {seen[node]} differs from the manifest's {pinned[node]}"
            )
    return None


async def _finish(
    interview: BaseInterview,
    outcome: Outcome,
    trial: _Trial,
    plan: Plan,
    pins: Pins,
    path: Sequence[BranchStep] = (),
    shared: SharedSpend | None = None,
) -> None:
    """Pin-check, persist, price and record one finished interview.

    A leaf's `shared` prefix, paid by another leaf, stays out of its price
    and the batch caps.
    """
    key = trial_key(trial.persona, pins, trial.index, path) if path else trial.key
    outcome.trial_key = key
    outcome.trial_index = trial.index
    if outcome.status != "infra" and outcome.assistant_models is not None:
        drift = _model_drift(outcome.assistant_models, pins.assistant_models)
        if drift:
            outcome.status = "infra"
            outcome.error = drift
    fidelity = None
    try:
        fidelity = await _persist(interview, outcome, plan)
    except Exception as exc:  # noqa: BLE001, persistence is best-effort, must not sink the batch
        msg = f"{interview.name}: evidence/write step failed (continuing): {exc!r}"
        print(msg, file=sys.stderr)  # noqa: T201, the driver's own log channel
    charged = outcome if shared is None else shared.deduct(outcome)
    cost_parts = price_outcome(charged, pins, plan.prices)
    plan.caps.add(charged, cost_parts)
    if plan.store is not None:
        record(
            plan.store,
            plan.batch,
            outcome,
            key,
            trial.index,
            judges={"fidelity": fidelity.model_dump(mode="json")} if fidelity else {},
            cost_eur=cost_parts.total(),
            judge_tokens=outcome.judge_tokens,
            cost_parts=cost_parts,
        )
    interview.log(f"DONE status={outcome.status} wall={outcome.wall_seconds}s")


async def _run_batch(
    trials: list[_Trial],
    client: AppClient,
    sim: SimUser,
    config: ConsoleConfig,
    plan: Plan,
    pins: Pins,
    budget: Budget | None = None,
) -> list[Outcome]:
    """Share `workers` slots among chat kinds; studies get their own `study_workers`.

    A branched persona's leaves all run inside its one study slot.
    """
    chat_slots = asyncio.Semaphore(plan.workers)
    study_slots = asyncio.Semaphore(plan.study_workers)

    async def _bounded(trial: _Trial) -> list[Outcome]:
        slots = study_slots if trial.persona.kind == "study" else chat_slots
        async with slots:
            return await _run_one(trial, client, sim, config, plan, pins, budget)

    grouped = await asyncio.gather(*(_bounded(trial) for trial in trials))
    return [outcome for group in grouped for outcome in group]


def _reuse_since(days: int | None) -> datetime | None:
    """Return the start of the reuse window, None when reuse is off."""
    return None if days is None else datetime.now(UTC) - timedelta(days=days)


def read_settings(config: ConsoleConfig) -> Settings:
    """Return the console store's settings as they are now."""
    db = open_db(config.db_path)
    try:
        return ScheduleStore(db).settings(config.priced_models())
    finally:
        db.close()


def _freeze_settings(config: ConsoleConfig, manifest: BatchManifest) -> None:
    """Copy the price table and the gate's k and threshold onto `manifest`.

    This happens at batch start, so the exit code and a later digest judge by the
    same gate.
    """
    settings = read_settings(config)
    manifest.prices = {
        model: rate for model, rate in settings.prices.items() if rate is not None
    }
    manifest.gate_k = settings.k
    manifest.gate_threshold = settings.threshold


class ForeignCurrencyError(Exception):
    """The instance bills in a currency the eur columns and caps cannot hold."""


def _require_eur(currency: str | None) -> None:
    """Refuse the batch when the instance bills in anything but EUR.

    An older app without the field is let through.
    """
    if currency not in (None, "EUR"):
        msg = (
            f"instance bills in {currency}, the console's eur columns and caps need EUR"
        )
        raise ForeignCurrencyError(msg)


async def drive(  # noqa: PLR0913 - the batch's fixed inputs and steps
    chosen: list[Persona],
    config: ConsoleConfig,
    plan: Plan,
    client: AppClient | None,
    sim: SimUser | None,
    manifest: BatchManifest,
    *,
    trials: int = 1,
    reuse_days: int | None = None,
) -> tuple[list[Outcome], Budget | None]:
    """Own an AppClient built from `config` unless one was injected for testing.

    Logs in once here, before any interview starts, as a fail-fast check of
    the credentials: the client logs in again on its own when the app's
    session expires.
    With a cap, the batch's run-cost ledger is built on the same client and handed back
    beside the outcomes. After login the pins are resolved once and written
    into `manifest`, which every trial's key and model check then read.
    """
    active_sim = sim or SimUser(sim_config(config))

    def _ledger(active: AppClient) -> Budget | None:
        if plan.cap_eur is None:
            return None
        return Budget(active, cap_eur=plan.cap_eur)

    async def _prepare(active: AppClient) -> None:
        await active.login()

    async def _pin(active: AppClient) -> Pins:
        version = await active.version()
        pins = resolve_pins(version, config)
        plan.watch.pinned = commit_from_version(version.get("version"))
        manifest.app_commit = pins.app_commit
        manifest.assistant_models = pins.assistant_models
        manifest.sim_model = pins.sim_model
        manifest.judge_model = pins.judge_model
        manifest.console_version = pins.console_version
        currency = version.get("currency")
        manifest.currency = currency if isinstance(currency, str) else None
        _require_eur(manifest.currency)
        return pins

    async def _run(active: AppClient) -> tuple[list[Outcome], Budget | None]:
        await _prepare(active)
        _freeze_settings(config, manifest)
        pins = await _pin(active)
        budget = _ledger(active)
        db = open_db(config.db_path)
        store = BatchStore(db)
        start_batch(store, manifest)
        try:
            outcomes = await _run_batch(
                _trials(chosen, pins, trials),
                active,
                active_sim,
                config,
                replace(
                    plan,
                    store=store,
                    reuse_since=_reuse_since(reuse_days),
                    prices=manifest.prices,
                ),
                pins,
                budget,
            )
            if budget is not None:
                try:
                    await budget.refresh()
                except (AppError, httpx.HTTPError) as exc:
                    # Every trial is stored: finish on the costs the ledger holds.
                    _make_logger(plan.batch)(f"final cost re-read failed: {exc}")
            store.finish_batch(
                plan.batch, datetime.now(UTC), _batch_totals(plan, budget)
            )
        finally:
            db.close()
        return outcomes, budget

    if client is not None:
        return await _run(client)
    async with AppClient(config) as owned_client:
        return await _run(owned_client)


def _batch_totals(plan: Plan, budget: Budget | None) -> BatchTotals:
    """Return what the batch spent, for its row.

    That is the run-cost ledger, the caps ledger and the commit drift it saw.
    """
    spent = plan.caps.spent()
    drift = plan.watch.drift
    totals = BatchTotals(
        cap_tokens_spent=spent.tokens,
        cap_eur_spent=spent.eur,
        commit_drift=drift.model_dump_json() if drift else None,
    )
    if budget is not None:
        spend = budget.spend()
        totals.cost_eur = spend.eur
        totals.cap_eur = spend.cap_eur
        totals.budget_exhausted = budget.exhausted()
    return totals
