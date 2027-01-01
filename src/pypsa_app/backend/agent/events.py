"""The turn event union and the node streamer that produces it."""

import asyncio
import enum
import json
import logging
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, get_args

from pydantic_ai import Agent, AgentRun, CallToolsNode
from pydantic_ai.exceptions import UsageLimitExceeded
from pydantic_ai.messages import (
    FunctionToolCallEvent,
    FunctionToolResultEvent,
    PartDeltaEvent,
    PartStartEvent,
    RetryPromptPart,
    TextPart,
    TextPartDelta,
    ToolReturnPart,
)
from pydantic_ai.messages import (
    ToolCallPart as ModelToolCallPart,
)

from pypsa_app.backend.agent import effects
from pypsa_app.backend.agent.effects import Effects
from pypsa_app.backend.errors import BudgetExhaustedError, DomainError
from pypsa_app.backend.schemas.agent import (
    BranchReportPart,
    ChangeCardPart,
    GraphNode,
    ToolCallPart,
)
from pypsa_app.backend.services.assistant.turn_changes import TurnChanges, live_card
from pypsa_app.backend.services.assistant.turn_scope import turn_scope
from pypsa_app.backend.services.assistant.turn_sink import (
    Base,
    ChangesRecorded,
    NewPart,
    TextDelta,
    ToolResult,
    TurnSignal,
    paths_since,
    tip_tree,
    workdir_tree,
)
from pypsa_app.backend.services.metering.wallets import check_credit

if TYPE_CHECKING:
    from pypsa_app.backend.agent.deps import TurnDeps

logger = logging.getLogger(__name__)

TREE_REQUEST_BUDGET = 80
MAX_CONCURRENT_SPAWNS = 4
SUMMARY_CAP = 200


@dataclass(frozen=True)
class Tag:
    """A delegated run's identity: its agent name and the parent's call id."""

    agent: str
    parent_id: str


class StreamEnd(enum.Enum):
    """The sentinel closing a turn's event queue."""

    END = enum.auto()


class TreeStopped(UsageLimitExceeded):
    """The turn's whole run tree has to stop.

    `detail` is for the person. `str()` is safe to log and trace.
    """

    def __init__(self, message: str, detail: str) -> None:
        super().__init__(message)
        self.message = message  # without the hint pydantic-ai appends
        self.detail = detail


class TreeBudgetExceeded(TreeStopped):
    """The turn's run tree spent its whole model-request budget."""

    def __init__(self, limit: int) -> None:
        text = f"Request budget of {limit} exhausted for this turn"
        super().__init__(text, detail=text)


class CreditExhausted(TreeStopped):
    """The user's wallet ran out of credit. Only `detail` names the balance."""

    def __init__(self, detail: str) -> None:
        super().__init__("Credit exhausted for this turn", detail=detail)


@dataclass
class TreeBudget:
    """Model requests left for a turn's whole run tree, shared by every run."""

    limit: int = TREE_REQUEST_BUDGET
    spent: int = 0

    async def spend(self, user_id: uuid.UUID) -> None:
        """Count one model request, refused past the limit or without credit."""
        # Counted before the await, so parallel runs cannot pass the limit.
        if self.spent >= self.limit:
            raise TreeBudgetExceeded(self.limit)
        self.spent += 1
        try:
            await check_credit(user_id)
        except BudgetExhaustedError as e:
            raise CreditExhausted(e.detail) from None


def summarize(content: object) -> str:
    text = json.dumps(content, default=str) if not isinstance(content, str) else content
    return text[:SUMMARY_CAP]


def tool_call_part(
    part: ModelToolCallPart,
    tag: Tag | None = None,
    call_effects: Effects | None = None,
) -> ToolCallPart:
    return ToolCallPart(
        type="tool-call",
        id=part.tool_call_id,
        name=part.tool_name,
        args=part.args_as_dict(),
        agent=tag.agent if tag else None,
        parent_id=tag.parent_id if tag else None,
        target=call_effects.target if call_effects else None,
    )


def tool_result(
    part: ToolReturnPart | RetryPromptPart, effects: Effects | None
) -> ToolResult:
    return ToolResult(
        part.tool_call_id,
        summarize(part.content),
        list(effects.touches) if effects else [],
    )


def _build_part(model: effects.Part, content: dict[str, Any]) -> NewPart | None:
    fields = {}
    for key, info in model.model_fields.items():
        if key == "type":
            continue
        if key in content:
            fields[key] = content[key]
        elif info.is_required():
            return None
    (kind,) = get_args(model.model_fields["type"].annotation)
    return NewPart(model.model_validate({"type": kind, **fields}))


def ref_parts(effects: Effects | None, content: object) -> list[NewPart]:
    """Return the parts a tool result adds to the message.

    One per `placed` item, else one. A write marked `unchanged` saved no version and
    adds none.
    """
    if effects is None or effects.part is None or not isinstance(content, dict):
        return []
    if content.get("unchanged"):
        return []
    placed = content.get("placed")
    items = placed if isinstance(placed, list) else [content]
    built = (_build_part(effects.part, item) for item in items)
    return [p for p in built if p is not None]


def _branch_report(
    call_id: str, node: GraphNode, result: dict[str, Any]
) -> BranchReportPart:
    """Return the part showing what a spawn tool's result reported."""
    report = result["report"] or {}
    if result["outcome"] != "done":
        # The note is written for the model and may hold a raw provider error.
        outcome, summary = "failed", "The branch failed before it could report."
    elif report.get("outcome") in ("not_reviewable", "not_diagnosable"):
        outcome, summary = "declined", report["reason"]
    else:
        outcome, summary = "reported", report.get("plain_summary")
    return BranchReportPart(
        type="branch-report",
        call_id=call_id,
        node=node,
        outcome=outcome,
        summary=summary or "",
        # A finished branch has a note only when it was cut short.
        partial=result["outcome"] == "done" and result["note"] is not None,
        dry_run_ok=report.get("dry_run_ok"),
        findings=report.get("findings", []),
    )


def _report_parts(
    effects: Effects | None, result: ToolReturnPart | RetryPromptPart
) -> list[NewPart]:
    """Return the report part of a spawn tool's result, none for any other."""
    target = effects.target if effects else None
    if target is None or target.edge != "spawn" or isinstance(result, RetryPromptPart):
        return []
    content = result.content
    if not isinstance(content, dict):
        return []
    return [NewPart(_branch_report(result.tool_call_id, target.node, content))]


def effects_of_tool(run: AgentRun[Any, Any], tool_name: str | None) -> Effects | None:
    """Return the effects the named tool declared, None for an unknown tool."""
    if tool_name is None:
        return None
    tool_def = run.ctx.deps.tool_manager.get_tool_def(tool_name)
    return effects.of(tool_def) if tool_def else None


def _live_card(deps: "TurnDeps", changes: TurnChanges) -> ChangeCardPart | None:
    """Read the live card on the turn user's access, None once it is refused.

    `calls._call_sync` would do, but `calls` imports `deps`, which imports this.
    """
    try:
        with turn_scope(
            deps.user_id, deps.project_id, action="live_card", write=False
        ) as (db, access):
            return live_card(db, access, changes)
    except DomainError:
        return None


def _went_through(result: ToolReturnPart | RetryPromptPart) -> bool:
    """Return False for a retried call or an `{"error": ...}` answer."""
    if isinstance(result, RetryPromptPart):
        return False
    return not (isinstance(result.content, dict) and "error" in result.content)


async def note_changes(
    deps: "TurnDeps",
    result: ToolReturnPart | RetryPromptPart,
    tool_effects: Effects | None,
) -> list[ChangesRecorded | NewPart]:
    """Note a study tool's step, then return the record and live card on change."""
    if (
        result.tool_name is not None
        and tool_effects
        and "study" in tool_effects.touches
        and _went_through(result)
    ):
        deps.turn_changes.note_study(result.tool_name)
    return await _recorded(deps)


async def _recorded(deps: "TurnDeps") -> list[ChangesRecorded | NewPart]:
    """Return the record and live card when the turn's changes moved, else nothing."""
    changes = deps.turn_changes
    if not changes.take_dirty():
        return []
    card = await asyncio.to_thread(_live_card, deps, changes)
    out: list[ChangesRecorded | NewPart] = [ChangesRecorded(changes.to_record())]
    if card is not None:
        out.append(NewPart(card))
    return out


class _Window:
    """Workflow snapshots around one node's workdir tool calls.

    The record says the turn is writing while the window is open, so a commit made
    meanwhile takes unrecorded changes as the turn's, except a user's upload.

    A node announces all its calls before any runs, so what changed between the
    first announce and the node's end is the turn's own, never an edit made
    while the model thinks. What someone else wrote through the app meanwhile stays
    theirs.
    """

    def __init__(self, deps: "TurnDeps") -> None:
        self._deps = deps
        self._opened = False
        self._writing = False
        self._before: Base | None = None

    async def open(self) -> list[ChangesRecorded | NewPart]:
        if self._opened:
            return []
        self._opened = True
        project = self._deps.project
        if project.folder_kind != "checkout":
            return []
        self._writing = True
        self._deps.turn_changes.start_writing()
        self._before = await self._snapshot(workdir_tree, self._deps.project_id)
        return await _recorded(self._deps)

    async def close(self) -> list[ChangesRecorded | NewPart]:
        if not self._opened:
            return []
        if self._before is None and self._deps.project.source_state == "unfilled":
            # A fill inside the window committed the filled tree.
            self._before = await self._snapshot(tip_tree, self._deps.project_id)
        if self._before is not None:
            paths = await self._snapshot(
                paths_since,
                self._deps.project_id,
                self._before,
                self._deps.message_id,
            )
            if paths is not None:
                self._deps.turn_changes.note_paths(paths)
        if self._writing:
            self._deps.turn_changes.stop_writing()
        return await _recorded(self._deps)

    async def abort(self) -> list[ChangesRecorded | NewPart]:
        """Stop writing for a failed node, whose edits may go unrecorded."""
        if not self._writing:
            return []
        self._deps.turn_changes.note_untracked()
        self._deps.turn_changes.stop_writing()
        return await _recorded(self._deps)

    async def _snapshot[**P, R](
        self, fn: Callable[P, R], *args: P.args, **kwargs: P.kwargs
    ) -> R | None:
        try:
            return await asyncio.to_thread(fn, *args, **kwargs)
        except Exception:
            # The turn's own paths are unknown now, so Undo leaves its files.
            logger.warning(
                "Failed to snapshot the workdir around a tool call",
                extra={"message_id": str(self._deps.message_id)},
                exc_info=True,
            )
            self._deps.turn_changes.note_untracked()
            return None


async def _tool_events(
    run: AgentRun[Any, Any], node: CallToolsNode[Any, Any], tag: Tag | None
) -> AsyncIterator[TurnSignal]:
    """Yield one call-tools node's calls and results, and what they changed."""
    deps = run.ctx.deps.user_deps
    window = _Window(deps)
    try:
        async with node.stream(run.ctx) as stream:
            async for event in stream:
                if isinstance(event, FunctionToolCallEvent):
                    call_effects = effects_of_tool(run, event.part.tool_name)
                    if call_effects and "workdir" in call_effects.touches:
                        for out in await window.open():
                            yield out
                    yield NewPart(tool_call_part(event.part, tag, call_effects))
                elif isinstance(event, FunctionToolResultEvent):
                    result = event.part
                    tool_effects = effects_of_tool(run, result.tool_name)
                    yield tool_result(result, tool_effects)
                    for out in _report_parts(tool_effects, result):
                        yield out
                    noted = await note_changes(deps, result, tool_effects)
                    for out in (*noted, *ref_parts(tool_effects, result.content)):
                        yield out
    except Exception:
        # A cancel passes by, so the turn keeps claiming the calls still in flight.
        for out in await window.abort():
            yield out
        raise
    for out in await window.close():
        yield out


async def stream_nodes(
    run: AgentRun[Any, Any],
    *,
    budget: TreeBudget,
    user_id: uuid.UUID,
    tag: Tag | None = None,
    stop: Callable[[], bool] | None = None,
) -> AsyncIterator[TurnSignal]:
    """Yield one agent run's text and tool events, tagging tool calls under `tag`.

    Returns after the first call-tools node once `stop()` is true, leaving the
    run's next node unrun.
    """
    async for node in run:
        if Agent.is_model_request_node(node):
            await budget.spend(user_id)
            async with node.stream(run.ctx) as stream:
                async for event in stream:
                    if tag is not None:
                        continue
                    if (
                        isinstance(event, PartStartEvent)
                        and isinstance(event.part, TextPart)
                        and event.part.content
                    ):
                        yield TextDelta(event.part.content)
                    elif isinstance(event, PartDeltaEvent) and isinstance(
                        event.delta, TextPartDelta
                    ):
                        yield TextDelta(event.delta.content_delta)
        elif Agent.is_call_tools_node(node):
            async for out in _tool_events(run, node, tag):
                yield out
            if stop is not None and stop():
                # Step past the node so `run.next_node` holds the unrun request.
                await run.next(node)
                return
