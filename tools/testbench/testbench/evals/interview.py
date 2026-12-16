"""The study interview state machine, ported from zygon's Interview.run/loop.

A study persona scopes with the consultant until a bundle is submitted,
then (unless `--until bundle`) waits for the run's verdict event and the
resume turn, through the oracle cap; the shared project, session, turn
bookkeeping and evidence live on `BaseInterview`.
"""

from __future__ import annotations

import copy
import json
import random
import re
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, cast
from uuid import UUID

import httpx

from testbench.client import BUNDLE_VERDICT_RE, AppError, TokenTotals
from testbench.evals.base import BaseInterview, elapsed, over_budget
from testbench.evals.branching import parse_point
from testbench.evals.budget import BudgetExhausted, BudgetWatch
from testbench.evals.outcome import Outcome, RunRecord, StudySnapshot
from testbench.evals.sim import (
    assign_closure,
    build_persona,
    is_confirmed,
    is_done,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path
    from random import Random

    from testbench.client import AppClient, AppCost, AskQuestion, TurnResult
    from testbench.config import BenchConfig
    from testbench.evals.branching import BranchStep
    from testbench.evals.budget import Budget
    from testbench.evals.outcome import Stage, Status
    from testbench.evals.personas import Persona
    from testbench.evals.sim import Closure, SimUser

Until = Literal["bundle", "results"]

_NEEDS_RERUN_CLOSURES = frozenset({"scripted", "rerun-replace", "rerun-compare"})
_SUBMIT_BUNDLE = "submit_bundle"
_RUN_ID_RE = re.compile(r'"run_id":\s*"([0-9a-f-]{36})"')
# The evidence file holding the folded config the latest bundle run executed.
RUN_CONFIG_ARTIFACT = "run-config.yaml"


def _is_bundle_turn(turn: TurnResult) -> bool:
    """True only for a `submit_bundle` call that actually dispatched a run.

    A tool name alone is a poor signal: a call the referee rejected (422,
    surfaced to the model as a retry prompt) or one that hit a transport or
    backend error still shows up in `tool_calls`, but never armed a monitor,
    so treating it as a bundle turn would send the interview into
    `wait_for_resume` to block for the full `run_timeout` on an event that is
    never coming. A dispatched run's summary is the JSON success body
    (`AgentBundleSubmitResponse`, `run_id` within its first 200 characters);
    a rejection's is either a plain retry message or an `{"error": ...}`
    object, neither of which contains that key, so checking for it is a
    reliable in-band signal without a backend change.
    """
    summary = turn.tool_summaries.get(_SUBMIT_BUNDLE)
    return summary is not None and '"run_id"' in summary


def _dispatched_run_id(turn: TurnResult) -> UUID | None:
    """The run a bundle turn dispatched, off its `submit_bundle` summary (the
    JSON success body, or its first 200 characters), so the budget ledger
    can watch the run before the settle event names it."""
    summary = turn.tool_summaries.get(_SUBMIT_BUNDLE) or ""
    try:
        body = json.loads(summary)
    except ValueError:
        body = None
    if isinstance(body, dict) and body.get("run_id"):
        return UUID(str(body["run_id"]))
    match = _RUN_ID_RE.search(summary)
    return UUID(match.group(1)) if match else None


def _parse_verdict(event_text: str) -> str:
    match = BUNDLE_VERDICT_RE.search(event_text)
    if match is None:
        msg = f"no bundle verdict found in event text: {event_text!r}"
        raise ValueError(msg)
    return match.group(1)


@dataclass(frozen=True)
class PointWatch:
    """The decision points `drive` pauses at: `ask:<key>`, `plan`, `closure`."""

    points: frozenset[str] = frozenset()

    def asks(self, asks: list[AskQuestion]) -> str | None:
        """The first watched `ask:<key>` point among a turn's questions."""
        for ask in asks:
            if f"ask:{ask.key}" in self.points:
                return f"ask:{ask.key}"
        return None


@dataclass
class Reached:
    """A paused interview, ready to fork.

    `message_id` is the assistant message to fork the session at. `asks` are
    the questions of that message. `carried_reply` is, at `plan`, the
    confirmation the sim wrote but the interview has not sent.
    """

    point: str
    message_id: UUID
    asks: list[AskQuestion] = field(default_factory=list)
    carried_reply: str | None = None


def _minus(total: TokenTotals, part: TokenTotals) -> TokenTotals:
    return TokenTotals(
        input=max(0, total.input - part.input),
        output=max(0, total.output - part.output),
        cache_read=max(0, total.cache_read - part.cache_read),
        cache_write=max(0, total.cache_write - part.cache_write),
    )


@dataclass(frozen=True)
class SharedSpend:
    """A fork point's spend so far, which its first forked child already pays."""

    tokens: TokenTotals
    sim_tokens: TokenTotals
    runs: int
    assistant_cost: AppCost | None

    def deduct(self, outcome: Outcome) -> Outcome:
        """`outcome` without the shared prefix, for pricing and the batch caps."""
        own = outcome.assistant_cost
        if own is not None and self.assistant_cost is not None:
            amount = max(0, own.amount - self.assistant_cost.amount)
            own = own.model_copy(update={"amount": amount})
        return outcome.model_copy(
            update={
                "tokens": _minus(outcome.tokens, self.tokens),
                "sim_tokens": _minus(outcome.sim_tokens, self.sim_tokens),
                "runs": outcome.runs[self.runs :],
                "assistant_cost": own,
            }
        )


@dataclass
class _InterviewState:
    """What the loop carries between turns, so `drive` can pause and a fork copy it."""

    status: Status = "max-turns"
    error: str | None = None
    tokens: TokenTotals = field(default_factory=TokenTotals)
    sim_tokens: TokenTotals = field(default_factory=TokenTotals)
    runs: list[RunRecord] = field(default_factory=list)
    checks: dict[Stage, StudySnapshot | None] = field(
        default_factory=lambda: {
            "scoping": None,
            "pre-bundle": None,
            "post-oracle": None,
        }
    )
    bundle_produced: bool = False
    post_result_turns: int = 0
    turns_used: int = 0
    results_presented: bool = False
    oracle_attempts: int = 0
    # Loop iterations so far, against the turn cap.
    iterations: int = 0
    # Message ids from before the latest bundle turn, for the resume wait.
    known: set[UUID] = field(default_factory=set)
    # The latest assistant message and its ask questions.
    last_message_id: UUID | None = None
    last_asks: list[AskQuestion] = field(default_factory=list)
    # The confirmation a plan pause held back, for a `confirm` branch to send.
    carried_reply: str | None = None
    wall_seconds: float = 0.0


class Interview(BaseInterview):
    """One simulated study interview against a live pypsa-app instance."""

    def __init__(  # noqa: PLR0913 - interface-fixed signature
        self,
        cand: Persona,
        client: AppClient,
        sim: SimUser,
        config: BenchConfig,
        *,
        batch: str,
        rng: Random,
        until: Until,
        project_id: UUID | None = None,
        log: Callable[[str], None] = print,
        budget: Budget | None = None,
        suffix: str = "",
    ) -> None:
        super().__init__(
            cand,
            client,
            sim,
            config,
            batch=batch,
            project_id=project_id,
            log=log,
            suffix=suffix,
        )
        self.cand = cand
        self.until = until
        self.budget = budget
        # Drawn once, up front, so it is known for the outcome even if setup
        # fails before the loop starts.
        self.closure, n_explore = assign_closure(cand, rng)
        self._persona_text = build_persona(cand, self.closure, n_explore, cand.voice)
        needs_bonus = self.closure in _NEEDS_RERUN_CLOSURES
        self._max_oracle = config.max_oracle + (1 if needs_bonus else 0)
        # The latest bundle run, whose executed config joins the evidence.
        self._last_run_id: UUID | None = None
        self._state = _InterviewState()
        # The branch answer the next loop iteration plays, set by `fork`.
        self._pending: BranchStep | None = None
        # The structured answers the next send carries, set with `_pending`.
        self._answers: list[dict[str, Any]] | None = None
        # The prefix spend another leaf pays, set by the branch driver.
        self.shared: SharedSpend | None = None

    def fork(
        self,
        step: BranchStep,
        session_id: UUID | None,
        project_id: UUID | None,
        name: str,
        log: Callable[[str], None] | None = None,
    ) -> Interview:
        """A copy of this paused interview on a forked session, taking `step`.

        The state, dialog and turns are deep copies. A `None` session is for a
        leaf that never got one. Without `log` the copy logs through this one.
        """
        child = copy.copy(self)
        vars(child).update(
            {
                "_state": copy.deepcopy(self._state),
                "dialog": copy.deepcopy(self.dialog),
                "turns": copy.deepcopy(self.turns),
                "_charts": copy.deepcopy(self._charts),
                "_report_ids": list(self._report_ids),
                "_session_id": session_id,
                "_project_id": project_id,
                "project_id": project_id,
                "name": name,
                "_pending": None,
                "log": log or self.log,
            }
        )
        child.apply(step)
        return child

    def apply(self, step: BranchStep) -> None:
        """Take `step` on this interview, in place.

        An ask or plan answer is played by the next loop iteration of `drive`
        (a `confirm` at a plan pause sends the held-back reply). A closure
        answer rebuilds the persona text now; its explore count is drawn from
        the interview's current name.
        """
        kind, _key = parse_point(step.point)
        if kind == "closure":
            vars(self).update(self._closure_fields(step.answer.value, self.name))
        else:
            self._pending = step

    async def abandon(self, reason: str, status: Status = "infra") -> Outcome:
        """End the interview with `status` and `reason`, keeping what it recorded."""
        self._state.status, self._state.error = status, reason
        return await self._finish()

    async def spend(self) -> SharedSpend:
        """What this interview has spent so far, its session's ledger included."""
        state = self._state
        return SharedSpend(
            tokens=state.tokens,
            sim_tokens=state.sim_tokens,
            runs=len(state.runs),
            assistant_cost=await self._assistant_cost(),
        )

    def _closure_fields(self, closure: str, name: str) -> dict[str, Any]:
        """The closure-dependent attributes for `closure`: the persona text and
        the oracle cap. The explore count comes from the leaf's `name`, so a
        leaf draws the same on every run."""
        n_explore = (
            random.Random(name).randint(1, 3)  # noqa: S311 - a draw, not a secret
            if closure == "explore"
            else 0
        )
        needs_bonus = closure in _NEEDS_RERUN_CLOSURES
        return {
            "closure": closure,
            "_persona_text": build_persona(
                self.cand,
                cast("Closure", closure),
                n_explore,
                self.cand.voice,
            ),
            "_max_oracle": self.config.max_oracle + (1 if needs_bonus else 0),
        }

    def skipped(self, reason: str) -> Outcome:
        """The outcome of an interview the batch never started (its cap was
        reached before its turn came): status `budget`, nothing else."""
        self.log(f"skipped: {reason}")
        return self._outcome(
            status="budget",
            error=reason,
            turns_used=0,
            bundle_produced=False,
            runs=[],
            checks={"scoping": None, "pre-bundle": None, "post-oracle": None},
            closure=self.closure,
            post_result_turns=0,
            wall_seconds=0.0,
            tokens=TokenTotals(),
            sim_tokens=TokenTotals(),
        )

    async def save_evidence(self, dir: Path) -> None:  # noqa: A002 - interface-fixed name
        await super().save_evidence(dir)
        content = await self._run_config()
        if content is not None:
            artifacts_dir = dir / "artifacts"
            artifacts_dir.mkdir(parents=True, exist_ok=True)
            (artifacts_dir / RUN_CONFIG_ARTIFACT).write_text(content)

    async def _run_config(self) -> str | None:
        """The folded config the latest bundle run executed: the run's own
        snapshot, else the session's newest `runs/<n>/config.yaml` under the
        instance's data dir. The bundle names its methods, and what a method
        sets reaches the run only through this fold."""
        if self._last_run_id is not None:
            try:
                content = await self.client.run_config(self._last_run_id)
            except (AppError, httpx.HTTPError) as exc:
                self.log(f"could not fetch the run config: {exc}")
            else:
                if content is not None:
                    return content
        root = self.config.instance_data_dir
        if root is None or self._project_id is None or self._session_id is None:
            return None
        runs = (
            root
            / "projects"
            / str(self._project_id)
            / ".pypsa-app"
            / "sessions"
            / str(self._session_id)
            / "runs"
        )
        configs = [
            path / "config.yaml"
            for path in (runs.iterdir() if runs.is_dir() else ())
            if path.name.isdigit() and (path / "config.yaml").is_file()
        ]
        if not configs:
            return None
        return max(configs, key=lambda path: int(path.parent.name)).read_text()

    def _budget_watch(self, dispatched: UUID | None) -> BudgetWatch | None:
        """The resume wait's poll hook when the batch keeps a capped ledger:
        tracks the run this turn dispatched and cancels it at the cap."""
        if self.budget is None or self.budget.cap_eur is None:
            return None
        if dispatched is not None:
            self.budget.track(dispatched)
        return BudgetWatch(self.budget, [dispatched] if dispatched else [])

    async def _run_cost(self, run_id: UUID) -> dict[str, Any]:
        """A settled run's cost block and EUR off the app's ledger."""
        cost = await self.client.run_cost(run_id)
        if self.budget is not None:
            self.budget.record(run_id, cost)
        if cost is None:
            return {}
        return {"cost": cost, "eur": cost.eur}

    async def run(self) -> Outcome:
        outcome = await self.drive(None)
        if isinstance(outcome, Reached):  # nothing is watched, so never
            msg = f"paused at {outcome.point} with nothing watched"
            raise TypeError(msg)
        return outcome

    async def _next_reply(self, watch: PointWatch | None) -> tuple[str, Reached | None]:
        """The user's next line: the pending branch answer, else the sim's.

        A confirmation the sim writes at a watched `plan` comes back as a
        `Reached` instead, unsent.
        """
        state = self._state
        pending, self._pending = self._pending, None
        extra = ""
        if pending is not None:
            kind, key = parse_point(pending.point)
            if kind == "plan":
                carried = state.carried_reply
                if pending.answer.value == "confirm" and carried is not None:
                    return carried, None
                return pending.answer.value, None
            if kind == "ask":
                extra = (
                    f"\nFor this reply only: the consultant has an open question "
                    f"'{key}'. Answer it by choosing '{pending.answer.value}'.\n"
                )
                self._answers = self._ask_answers(key, pending.answer.value)
        reply = await self._sim_reply(self.dialog, extra)
        state.sim_tokens = state.sim_tokens + reply.tokens
        if (
            pending is None
            and watch is not None
            and "plan" in watch.points
            and state.last_message_id is not None
            and is_confirmed(reply.text)
        ):
            state.carried_reply = reply.text
            return reply.text, Reached(
                "plan", state.last_message_id, state.last_asks, reply.text
            )
        return reply.text, None

    def _ask_answers(self, key: str | None, value: str) -> list[dict[str, Any]]:
        for ask in self._state.last_asks:
            if ask.key == key:
                return [{"question_id": ask.id, "values": [value]}]
        msg = f"no open question {key!r} to answer"
        raise ValueError(msg)

    def _reached_after(
        self, turn: TurnResult, watch: PointWatch | None, *, closure: bool = False
    ) -> Reached | None:
        if watch is None:
            return None
        if closure and "closure" in watch.points:
            return Reached("closure", turn.message_id, turn.asks)
        point = watch.asks(turn.asks)
        if point is not None:
            return Reached(point, turn.message_id, turn.asks)
        return None

    async def drive(self, watch: PointWatch | None) -> Outcome | Reached:  # noqa: PLR0912, PLR0915 - the state machine is one flow
        """Run the loop to an outcome, or to the first watched decision point.

        A `Reached` leaves the interview resumable: `fork` it, or `apply` a
        step and call `drive` again. Watched points are `ask:<key>`, `plan`
        (a sim confirmation, unsent) and `closure`, which wins over an ask on
        the same turn.
        """
        state = self._state
        segment = time.monotonic()
        try:
            session_id = self._session_id
            if session_id is None:
                project_id = await self._ensure_project(workflow=True)
                session_id = await self._open_session(project_id)

            while state.iterations < self.cand.turn_cap(self.config.max_turns):
                reply_text, reached = await self._next_reply(watch)
                if reached is not None:
                    return reached
                state.iterations += 1
                answers, self._answers = self._answers, None
                if state.results_presented:
                    state.post_result_turns += 1
                self.dialog.append(("user", reply_text))

                if state.results_presented and is_done(reply_text):
                    state.status = "complete"
                    break

                state.turns_used += 1
                state.known = await self.client.message_ids(session_id)
                t0 = time.monotonic()
                turn = await self._send_retrying(session_id, reply_text, answers)
                self._note_turn(turn)
                state.tokens = state.tokens + turn.tokens
                self._record(turn, user=reply_text, seconds=elapsed(t0))

                if over_budget(state.tokens, self.config.token_cap):
                    state.status = "budget"
                    break

                if not _is_bundle_turn(turn):
                    if not state.bundle_produced:
                        state.checks["scoping"] = await self._snapshot(
                            session_id, "scoping"
                        )
                    if (reached := self._reached_after(turn, watch)) is not None:
                        return reached
                    continue

                # The bundle stage may repeat if a fail verdict's resume turn
                # resubmits a bundle.
                state.bundle_produced = True
                terminal_status: Status | None = None
                dispatched = _dispatched_run_id(turn)
                self._last_run_id = dispatched or self._last_run_id
                reached = None
                while True:
                    state.checks["pre-bundle"] = await self._snapshot(
                        session_id, "pre-bundle"
                    )
                    state.oracle_attempts += 1
                    if self.until == "bundle":
                        terminal_status = "complete"
                        break
                    if state.oracle_attempts > self._max_oracle:
                        terminal_status = "stalled"
                        break

                    t0 = time.monotonic()
                    try:
                        (
                            event_text,
                            event_run_ids,
                            resume_turn,
                        ) = await self.client.wait_for_resume(
                            session_id,
                            state.known,
                            on_poll=self._budget_watch(dispatched),
                        )
                    except BudgetExhausted as exc:
                        self.log(str(exc))
                        terminal_status = "budget"
                        break
                    wall = elapsed(t0)
                    self._note_turn(resume_turn)
                    state.tokens = state.tokens + resume_turn.tokens
                    self._record(resume_turn, user=None, seconds=wall, event=event_text)

                    # The settle event names the run(s) it reports on. The
                    # dispatching turn itself carries no run-ref.
                    # The budget check runs after this, so it never drops a
                    # completed oracle run from the record.
                    verdict = _parse_verdict(event_text)
                    for run_id in event_run_ids:
                        self._last_run_id = run_id
                        run_status = await self.client.run_status(run_id)
                        state.runs.append(
                            RunRecord(
                                run_id=run_id,
                                status=run_status,
                                verdict=verdict,
                                wall_seconds=wall,
                                **await self._run_cost(run_id),
                            )
                        )
                    if verdict == "pass":
                        state.checks["post-oracle"] = await self._snapshot(
                            session_id, "post-oracle"
                        )
                        state.results_presented = True
                    reached = self._reached_after(
                        resume_turn, watch, closure=verdict == "pass"
                    )

                    if over_budget(state.tokens, self.config.token_cap):
                        terminal_status = "budget"
                        break
                    if verdict == "pass":
                        break
                    if verdict == "infra-error":
                        terminal_status = "infra"
                        break
                    # Only a fail verdict reaches here, continue unless the
                    # resume turn resubmitted a bundle.
                    if not _is_bundle_turn(resume_turn):
                        break
                    reached = None
                    dispatched = _dispatched_run_id(resume_turn)
                    self._last_run_id = dispatched or self._last_run_id
                    state.known = await self.client.message_ids(session_id)

                if terminal_status is not None:
                    state.status = terminal_status
                    break
                if reached is not None:
                    return reached
            # Falling out of the loop without a break leaves status at its
            # initial max-turns value.
        except Exception as exc:  # noqa: BLE001 - recorded as infra, never raised
            state.status, state.error = "infra", repr(exc)
        finally:
            state.wall_seconds += elapsed(segment)

        return await self._finish()

    async def _finish(self) -> Outcome:
        state = self._state
        assistant_cost = await self._assistant_cost()
        return self._outcome(
            status=state.status,
            assistant_cost=assistant_cost,
            error=state.error,
            turns_used=state.turns_used,
            bundle_produced=state.bundle_produced,
            runs=state.runs,
            run_dispatched=self._last_run_id is not None,
            checks=state.checks,
            closure=self.closure,
            post_result_turns=state.post_result_turns,
            wall_seconds=state.wall_seconds,
            tokens=state.tokens,
            sim_tokens=state.sim_tokens,
        )

    def _note_turn(self, turn: TurnResult) -> None:
        self._state.last_message_id = turn.message_id
        self._state.last_asks = turn.asks
