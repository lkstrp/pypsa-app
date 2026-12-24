"""What every interview kind shares: the session, the dialog, the evidence.

A subclass drives the loop (`run`) its kind needs - a study's state machine
over bundle, run and resume, or a chat's plain exchange until the sim says
DONE - on top of the project, session, turn bookkeeping and evidence
download kept here.
"""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING, Any
from uuid import UUID

from console.client import AppError, TokenTotals, TurnInProgress
from console.evals.outcome import (
    ChartEvidence,
    Evidence,
    Outcome,
    StudySnapshot,
    TurnRecord,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from console.client import AppClient, AppCost, TurnResult
    from console.config import ConsoleConfig
    from console.evals.personas import Persona
    from console.evals.sim import Dialog, SimReply, SimUser

# Module global so tests can monkeypatch it to 0 and keep the retry path fast.
SIM_RETRY_DELAY = 20.0


class TurnErroredTwiceError(Exception):
    """A consultant turn errored on both the original send and its resend."""


def consultant_text(turn: TurnResult) -> str:
    """Return the turn's text, with a line per tool call and per ask question."""
    questions = [
        f"[question {ask.key}: {ask.question}"
        + (f" | options: {', '.join(ask.options)}" if ask.options else "")
        + "]"
        for ask in turn.asks
    ]
    lines = [turn.text, *(f"[tool: {name}]" for name in turn.tool_calls), *questions]
    return "\n".join(lines)


def over_budget(tokens: TokenTotals, cap: int) -> bool:
    return tokens.input + tokens.output > cap


class BaseInterview:
    """One simulated interview against a live pypsa-app instance."""

    def __init__(  # noqa: PLR0913 - interface-fixed signature
        self,
        persona: Persona,
        client: AppClient,
        sim: SimUser,
        config: ConsoleConfig,
        *,
        batch: str,
        project_id: UUID | None = None,
        log: Callable[[str], None] = print,
        suffix: str = "",
    ) -> None:
        self.persona = persona
        self.client = client
        self.sim = sim
        self.config = config
        self.batch = batch
        self.project_id = project_id
        self.log = log
        self.name = f"{batch}-{persona.name}{suffix}"
        # The model the app reports for the session, once it is open.
        self._session_models: dict[str, str] | None = None
        self._persona_text = ""
        self._session_id: UUID | None = None
        self._project_id: UUID | None = project_id
        # Every `chart` and `chart-ref` part over the interview, in order, and
        # every report its messages link with its project, first-seen order. A
        # fork gives the copies new ids, so an id only resolves in its own project.
        self._charts: list[dict[str, Any]] = []
        self._reports: list[tuple[UUID, str]] = []
        self.dialog: Dialog = []
        self.turns: list[TurnRecord] = []

    @property
    def session_id(self) -> UUID | None:
        return self._session_id

    async def run(self) -> Outcome:
        """Drive the interview to its outcome; each kind's loop."""
        raise NotImplementedError

    # setup

    async def _ensure_project(self, *, workflow: bool) -> UUID:
        """Return the project the session lives in: the one given, else a fresh one.

        A fresh project fills its source when the assistant first needs it, so
        with `workflow` one that has none to fill raises before any turn.
        """
        if self._project_id is None:
            self._project_id = await self.client.create_project(f"eval-{self.name}")
            if workflow:
                await self.client.require_workflow(self._project_id)
        return self._project_id

    async def _open_session(self, project_id: UUID) -> UUID:
        row = await self.client.create_session(
            project_id, self.name, model_overrides=self.config.node_models
        )
        self._session_id = UUID(str(row["id"]))
        self._session_models = row.get("node_models")
        return self._session_id

    # the exchange

    async def _sim_reply(self, dialog: Dialog, extra: str = "") -> SimReply:
        """Return the sim's next line.

        `extra` is appended to the persona instructions for this reply only.
        """
        persona = self._persona_text + extra
        try:
            return await self.sim.reply(persona, dialog)
        except Exception as exc:  # noqa: BLE001 - retry once, then infra
            self.log(f"sim reply failed ({exc!r}), retrying")
            await asyncio.sleep(SIM_RETRY_DELAY)
            return await self.sim.reply(persona, dialog)

    async def _send_retrying(
        self,
        session_id: UUID,
        content: str,
        answers: list[dict[str, Any]] | None = None,
    ) -> TurnResult:
        """Send one user message, resending once on an errored turn.

        A 409 means the session is mid-turn (a resume the app started on its
        own, say): that turn is awaited to its end first, then the send is
        retried once.
        """
        try:
            turn = await self.client.send(session_id, content, answers)
        except TurnInProgress:
            self.log("a turn is already in progress, waiting for it")
            live = await self.client.live_message_id(session_id)
            if live is not None:
                await self.client.wait_for_turn(session_id, live)
            turn = await self.client.send(session_id, content, answers)
        if turn.status == "error":
            self.log("turn errored, resending")
            turn = await self.client.send(session_id, content, answers)
            if turn.status == "error":
                msg = "consultant turn errored twice"
                raise TurnErroredTwiceError(msg)
        return turn

    def _record(
        self,
        turn: TurnResult,
        *,
        user: str | None,
        seconds: float,
        event: str | None = None,
    ) -> None:
        """Book one assistant turn: the dialog line, the figures, the record."""
        if event is not None:
            self.dialog.append(("consultant", event))
        self.dialog.append(("consultant", consultant_text(turn)))
        self._charts.extend(turn.charts)
        if self._project_id is not None:
            self._reports.extend((self._project_id, rid) for rid in turn.report_ids)
        self.turns.append(
            TurnRecord(
                index=len(self.turns),
                user=user,
                event=event,
                text=turn.text,
                status=turn.status,
                tool_calls=turn.calls,
                charts=len(turn.charts),
                report_ids=turn.report_ids,
                tokens=turn.tokens,
                seconds=round(seconds, 3),
            )
        )

    async def _assistant_cost(self) -> AppCost | None:
        """Return the session's assistant cost off the app's ledger.

        It is left unrecorded when the read fails.
        """
        if self._session_id is None:
            return None
        try:
            return await self.client.session_cost(self._session_id)
        except Exception as exc:  # noqa: BLE001 - the cost is a record, not a result
            self.log(f"assistant cost unavailable: {exc!r}")
            return None

    def _outcome(self, **fields: Any) -> Outcome:
        """Return the outcome with every shared identity field filled in."""
        return Outcome(
            name=self.name,
            batch=self.batch,
            kind=self.persona.kind,
            key=self.persona.key,
            topic=self.persona.topic,
            country=self.persona.country,
            assistant_models=self._session_models,
            session_id=self._session_id,
            project_id=self._project_id,
            report_ids=list(dict.fromkeys(rid for _, rid in self._reports)),
            charts=len(self._charts),
            **fields,
        )

    def skipped(self, reason: str) -> Outcome:
        """Return the outcome of an interview the batch never started.

        Its cap was reached before its turn came: status `budget`, nothing else.
        """
        self.log(f"skipped: {reason}")
        return self._outcome(
            status="budget",
            error=reason,
            turns_used=0,
            wall_seconds=0.0,
            tokens=TokenTotals(),
            sim_tokens=TokenTotals(),
        )

    # study snapshot

    async def _snapshot(self, session_id: UUID, stage: str) -> StudySnapshot:
        """Return the session's study as it stands.

        It is tagged with the interview's `stage`.
        """
        study = await self.client.study(session_id)
        return StudySnapshot.from_study(study, stage)

    # evidence

    async def collect_evidence(self) -> Evidence:
        """Fetch the interview's reports and charts, best-effort."""
        if self._session_id is None:
            return Evidence()
        return Evidence(
            report=await self._collect_reports(), charts=await self._collect_charts()
        )

    async def _collect_reports(self) -> str | None:
        sections: list[str] = []
        for project_id, report_id in dict.fromkeys(self._reports):
            try:
                report = await self.client.report(project_id, report_id)
            except AppError as exc:
                self.log(f"could not fetch report {report_id}: {exc}")
                continue
            sections.append(
                f"## {report['name']}\n\n{report['body'].get('markdown') or ''}"
            )
        if not sections:
            return None
        return "\n\n".join(sections).rstrip() + "\n"

    async def _collect_charts(self) -> list[ChartEvidence]:
        boards: dict[tuple[str, str, str], dict[str, Any] | None] = {}
        charts: list[ChartEvidence] = []
        for part in self._charts:
            if part.get("type") == "chart":
                if (drawn := await self._read_chart(part)) is None:
                    continue
                definition, title = drawn["definition"], part["title"]
            else:
                address = part["address"]
                # The section is the board's scope kind, the surface names its scope.
                key = (
                    str(part["project_id"]),
                    address["section"],
                    address["surface"].partition(":")[2],
                )
                if key not in boards:
                    boards[key] = await self._read_board(*key)
                found = next(
                    (
                        figure
                        for figure in (boards[key] or {}).get("figures", [])
                        if figure["entry_id"] == address["item"]
                    ),
                    None,
                )
                if found is None:
                    self.log(f"could not resolve chart-ref {address['item']}")
                    continue
                definition, title = found["definition"], found["title"]
            charts.append(ChartEvidence(kind=definition["source"], title=title))
        return charts

    async def _read_chart(self, part: dict[str, Any]) -> dict[str, Any] | None:
        try:
            return await self.client.chart(UUID(part["project_id"]), part["address"])
        except AppError as exc:
            self.log(f"could not fetch the chart {part['address']}: {exc}")
            return None

    async def _read_board(
        self, project_id: str, scope_kind: str, scope_id: str
    ) -> dict[str, Any] | None:
        try:
            return await self.client.board(UUID(project_id), scope_kind, scope_id)
        except AppError as exc:
            self.log(f"could not fetch the {scope_kind} board {scope_id}: {exc}")
            return None


def elapsed(start: float) -> float:
    return round(time.monotonic() - start, 3)
