"""Spawn tools: each spawn edge is one tool that runs its target on a side branch.

A family may export `async def on_report(deps, step_id, report, partial)`, called
before a report is filed, and `report_touches`, the resources that hook writes.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError
from pydantic_ai import Agent, RunContext
from pydantic_ai.exceptions import UsageLimitExceeded
from pydantic_ai.messages import ModelMessagesTypeAdapter
from pydantic_ai.tools import Tool, ToolDefinition
from pydantic_ai.toolsets import FunctionToolset
from pydantic_ai.usage import RunUsage, UsageLimits

from contextgraph import NodeKind
from contextgraph.nodes import handle_fields
from pypsa_app.backend.agent import calls
from pypsa_app.backend.agent import model as model_seam
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.events import (
    CreditExhausted,
    Tag,
    TreeStopped,
    stream_nodes,
)
from pypsa_app.backend.agent.loop import failure_message, strip_instructions
from pypsa_app.backend.agent.tree import TreeError
from pypsa_app.backend.observability import telemetry
from pypsa_app.backend.schemas.agent import CallTarget, GraphNode
from pypsa_app.backend.services.assistant import side_branch

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from contextlib import AbstractContextManager

    from opentelemetry.trace import Span
    from sqlalchemy.orm import Session

    from contextgraph import Fields, Graph, Node
    from pypsa_app.backend.observability.telemetry import StepWalk
    from pypsa_app.backend.services.assistant.turn_types import ModelConfig

logger = logging.getLogger(__name__)

SALVAGE_ASK = (
    "Produce your final structured output now from what you already found, and "
    "state clearly in it that the investigation was cut short."
)
SALVAGE_PROMPT = (
    "Your request budget is exhausted and you cannot call any more tools. "
    + SALVAGE_ASK
)
# The wind-down request plus one output-validation retry.
SALVAGE_REQUEST_LIMIT = 2
SIDE_REQUEST_LIMIT = 24
CUT_SHORT = "cut short by the request budget"


def _halt_prompt(reason: str) -> str:
    return f"You are waiting on {reason} and cannot call any more tools. {SALVAGE_ASK}"


NOTE_DESCRIPTION = "A short note for the agent, next to the fields."
_NOTE_CAP = 500  # as long as the engine's failure notes


class NodeBuildError(TreeError):
    """A graph node could not be turned into an agent, the message names it."""

    def __init__(self, node_id: str, detail: str) -> None:
        super().__init__(f"node '{node_id}': {detail}")


def _target_families(graph: Graph, target: str, families: Sequence[Any]) -> list[Any]:
    ids = set(graph.node(target).tools)
    return [f for f in families if f.toolset.id in ids]


def edge_args_schema(node_id: str, target: str, accepts: type[Fields] | None) -> dict:
    schema: dict[str, Any] = (
        accepts.model_json_schema()
        if accepts is not None
        else {"type": "object", "properties": {}}
    )
    schema.pop("title", None)
    for name in handle_fields(accepts):
        schema["properties"].pop(name, None)
        if name in schema.get("required", ()):
            schema["required"].remove(name)
    _drop_unused_defs(schema)
    properties = dict(schema.get("properties", {}))
    if "note" in properties:
        msg = f"target '{target}' accepts a field named 'note', which is the note"
        raise NodeBuildError(node_id, msg)
    properties["note"] = {
        "anyOf": [{"type": "string"}, {"type": "null"}],
        "default": None,
        "description": NOTE_DESCRIPTION,
    }
    return {**schema, "properties": properties, "additionalProperties": False}


def _drop_unused_defs(schema: dict[str, Any]) -> None:
    """Remove the `$defs` nothing refers to, such as a dropped field's own."""
    defs = schema.get("$defs")
    if not defs:
        return
    kept: dict[str, Any] = {}
    pending = [{k: v for k, v in schema.items() if k != "$defs"}]
    while pending:
        body = json.dumps(pending.pop())
        for name, definition in defs.items():
            if name not in kept and f"#/$defs/{name}" in body:
                kept[name] = definition
                pending.append(definition)
    if kept:
        schema["$defs"] = kept
    else:
        del schema["$defs"]


def spawn_tools(
    graph: Graph,
    node_id: str,
    families: Sequence[Any],
    agents: Mapping[str, Agent[TurnDeps, Any]] | None = None,
) -> FunctionToolset[TurnDeps]:
    """Return the toolset holding one tool per spawn edge of `node_id`.

    `agents` is read at call time, so the runner may fill it after the toolsets.
    """
    toolset: FunctionToolset[TurnDeps] = FunctionToolset(id=f"spawn:{node_id}")
    book: Mapping[str, Agent[TurnDeps, Any]] = agents if agents is not None else {}
    for edge in graph.spawn_edges(node_id):
        target = edge.target
        node = graph.node(target)
        if node.kind is NodeKind.JOB:
            continue
        if not node.description.strip():
            msg = f"spawn target '{target}' has no description"
            raise NodeBuildError(node_id, msg)
        toolset.add_tool(_tool(graph, node_id, target, families, book))
    return toolset


def _tool(
    graph: Graph,
    node_id: str,
    target: str,
    families: Sequence[Any],
    agents: Mapping[str, Agent[TurnDeps, Any]],
) -> Tool[TurnDeps]:
    node = graph.node(target)
    held = _target_families(graph, target, families)

    async def call(ctx: RunContext[TurnDeps], **kwargs: Any) -> dict[str, Any]:
        note = kwargs.pop("note", None)
        return await run_spawn(
            ctx.deps,
            ctx,
            target,
            kwargs,
            note,
            graph=graph,
            agents=agents,
            families=families,
        )

    async def prepare(
        ctx: RunContext[TurnDeps], tool_def: ToolDefinition
    ) -> ToolDefinition | None:
        return tool_def if all(f.available(ctx.deps) for f in held) else None

    tool = Tool[TurnDeps].from_schema(
        call,
        name=target,
        description=node.description.strip(),
        json_schema=edge_args_schema(node_id, target, node.accepts),
        takes_ctx=True,
    )
    tool.prepare = prepare
    touched = {r for f in held for r in getattr(f, "report_touches", ())}
    led_to = CallTarget(edge="spawn", node=GraphNode(id=target, title=node.title))
    tool.metadata = {
        "touches": sorted(touched),
        "part": None,
        "target": led_to.model_dump(),
    }
    return tool


def _brief(fields: Mapping[str, Any], note: str | None) -> str:
    parts = [json.dumps(fields)] if fields else []
    if note:
        parts.append(note)
    return "\n\n".join(parts) or "(no brief)"


async def _transact[T](deps: TurnDeps, fn: Callable[[Session], T], action: str) -> T:
    """Run `fn` on a fresh session in one committed write transaction."""
    return await calls.call(
        deps,
        lambda db, _access: side_branch.write_transaction(db, fn),
        action=action,
        write=True,
    )


@dataclass
class _Child:
    """One child run: what it runs on, and what it left behind."""

    ctx: RunContext[TurnDeps]
    deps: TurnDeps
    agent: Agent[TurnDeps, Any]
    graph: Graph
    target: str
    report: type[Fields]
    brief: str
    config: ModelConfig
    usage: RunUsage = field(default_factory=RunUsage)
    output: Fields | None = None
    messages: list[Any] = field(default_factory=list)
    partial: bool = False


async def _drive(child: _Child) -> None:
    """Run the child's agent on its brief, salvaging a report on a halt or no budget."""
    parent = child.ctx.deps
    assert child.ctx.tool_call_id is not None  # noqa: S101 run_spawn checked it
    tag = Tag(agent=child.target, parent_id=child.ctx.tool_call_id)
    built = model_seam.build_model(child.config)
    async with parent.slots:
        history: list[Any] | None = None
        prompt = SALVAGE_PROMPT
        try:
            async with child.agent.iter(
                child.brief,
                deps=child.deps,
                model=built,
                usage=child.usage,
                usage_limits=UsageLimits(request_limit=SIDE_REQUEST_LIMIT),
            ) as run:
                async for event in stream_nodes(
                    run,
                    budget=parent.budget,
                    user_id=parent.user_id,
                    tag=tag,
                    stop=lambda: child.deps.halt is not None,
                ):
                    await parent.events.put(event)
                if run.result is None and child.deps.halt is not None:
                    # A halt leaves the request carrying the tool returns unrun.
                    history = run.all_messages()
                    if Agent.is_model_request_node(run.next_node):
                        history.append(run.next_node.request)
                    prompt = _halt_prompt(child.deps.halt)
        except TreeStopped:
            child.messages = run.all_messages()
            raise
        except UsageLimitExceeded:
            history = run.all_messages()
        if history is not None:
            child.partial = True
            salvager: Agent[TurnDeps, Any] = Agent(
                name=child.target,
                deps_type=TurnDeps,
                instructions=(child.graph.prose(child.target) or "").strip(),
                output_type=child.report,
            )
            # A fresh usage, the exhausted one would trip the salvage limit.
            salvage_usage = RunUsage()
            try:
                async with salvager.iter(
                    prompt,
                    message_history=history,
                    deps=child.deps,
                    model=built,
                    usage=salvage_usage,
                    usage_limits=UsageLimits(request_limit=SALVAGE_REQUEST_LIMIT),
                ) as run:
                    async for event in stream_nodes(
                        run, budget=parent.budget, user_id=parent.user_id, tag=tag
                    ):
                        await parent.events.put(event)
            except TreeStopped:
                child.messages = run.all_messages()
                raise
            finally:
                child.usage.incr(salvage_usage)
        child.messages = run.all_messages()
        if run.result is None:
            msg = "the node ended without a report"
            raise RuntimeError(msg)
        child.output = run.result.output


async def _run_hooks(
    child: _Child, families: Sequence[Any], step_id: str
) -> str | None:
    """Call the `on_report` hook of each of the target's families, return a failure."""
    assert child.output is not None  # noqa: S101 only a done run files a report
    try:
        for family in _target_families(child.graph, child.target, families):
            hook = getattr(family, "on_report", None)
            if hook is not None:
                await hook(child.deps, step_id, child.output, child.partial)
    except Exception:
        logger.warning(
            "Report hook failed", extra={"node": child.target}, exc_info=True
        )
        return "the report could not be processed"
    return None


def _validated(
    node: Node, fields: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]] | str:
    """Return the accepted fields as python and as JSON, or the reason they fail."""
    if node.accepts is None:
        return ({}, {}) if not fields else f"{node.id} takes no fields"
    try:
        # JSON mode turns the model's lists into the tuples the strict fields want.
        valid = node.accepts.model_validate_json(json.dumps(fields))
    except ValidationError as e:
        return f"{node.id}: {e}"
    return valid.model_dump(), valid.model_dump(mode="json")


async def run_spawn(  # noqa: PLR0913 the graph, agents and families come with the tool
    deps: TurnDeps,
    ctx: RunContext[TurnDeps],
    target: str,
    fields: dict[str, Any],
    note: str | None,
    *,
    graph: Graph,
    agents: Mapping[str, Agent[TurnDeps, Any]],
    families: Sequence[Any],
) -> dict[str, Any]:
    """Run the target's agent on a side branch and return the tool result.

    The result is `{"outcome": "done"|"failed", "report": {...}|None, "note": ...}`.
    """
    if ctx.tool_call_id is None:
        msg = "run_spawn must run inside a tool call"
        raise RuntimeError(msg)
    node = graph.node(target)
    assert node.report is not None  # noqa: S101 the runner refuses such a node at boot
    tool_call_id = ctx.tool_call_id
    started_at = datetime.now(UTC).replace(tzinfo=None)
    checked = _validated(node, fields)
    if isinstance(checked, str):
        return _failed(checked)
    accepted, shown = checked

    try:
        opened = await _transact(
            deps,
            lambda db: side_branch.open_branch(
                db, graph, deps.session_id, deps.step_id, target, accepted, note
            ),
            f"spawn_{target}",
        )
    except calls.CallError as e:
        return _failed(str(e))
    if isinstance(opened, str):
        return _failed(opened)

    child = _Child(
        ctx=ctx,
        deps=replace(
            deps,
            step_id=opened.step_id,
            node_id=target,
            halt=None,
            moved=None,
            received={},
            received_note=None,
            walk=None,
        ),
        agent=agents[target],
        graph=graph,
        target=target,
        report=node.report,
        brief=_brief(shown, note),
        config=opened.config,
    )
    error: str | None = None
    report_note: str | None = None

    def close(db: Session) -> side_branch.Closed:
        usage = child.usage
        return side_branch.close_branch(
            db,
            graph,
            session_id=deps.session_id,
            message_id=deps.message_id,
            opened=opened,
            agent=target,
            call_id=tool_call_id,
            brief={"fields": shown, "note": note},
            report=child.output,
            report_note=report_note,
            failure=error,
            transcript=ModelMessagesTypeAdapter.dump_python(
                strip_instructions(child.messages), mode="json"
            ),
            usage={
                "requests": usage.requests,
                "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
                "cache_read_tokens": usage.cache_read_tokens,
                "cache_write_tokens": usage.cache_write_tokens,
            },
            started_at=started_at,
        )

    with _node_span(target, opened.walk) as span:
        # A cancel anywhere before the close commits leaves a cancelled report.
        try:
            error, exhausted = await _run_child(child, span)
            report_note = None
            if child.partial and error is None:
                halt = child.deps.halt
                report_note = (
                    CUT_SHORT if halt is None else f"cut short while waiting on {halt}"
                )
            if error is None:
                error = await _run_hooks(child, families, opened.step_id)
            closed = await _close(deps, graph, opened.branch_id, target, close)
        except asyncio.CancelledError:
            try:
                walk = await asyncio.shield(_cancel(deps, graph, opened.branch_id))
                _set_walk(span, walk)
            except Exception:
                logger.warning("Cancelling a side branch failed", exc_info=True)
            raise
        _set_walk(span, closed.walk)

    if exhausted is not None:
        raise exhausted
    if closed.failure is not None:
        return _failed(closed.failure)
    assert child.output is not None  # noqa: S101 done means a report was filed
    return {
        "outcome": "done",
        "report": child.output.model_dump(mode="json"),
        "note": report_note,
    }


def _node_span(target: str, walk: StepWalk | None) -> AbstractContextManager[Span]:
    """Return the child's span, without its walk when that could not be read."""
    if walk is None:
        return telemetry.role_span(f"node:{target}")
    return telemetry.node_span(walk)


def _set_walk(span: Span, walk: StepWalk | None) -> None:
    if walk is not None:
        telemetry.set_walk(span, walk)


async def _run_child(
    child: _Child, span: Span
) -> tuple[str | None, TreeStopped | None]:
    """Drive the child, return its failure and the stop of the whole tree."""
    try:
        await _drive(child)
    except TreeStopped as e:
        telemetry.record_error(span, e)
        out_of_credit = isinstance(e, CreditExhausted)
        return "credit exhausted" if out_of_credit else "request budget exhausted", e
    except Exception as e:
        telemetry.record_error(span, e)
        logger.warning(
            "Spawned node failed", extra={"node": child.target}, exc_info=True
        )
        return failure_message(e), None
    finally:
        # Tool calls stay with the caller, its tool-call budget is its own.
        child.ctx.usage.incr(replace(child.usage, tool_calls=0))
    return None, None


async def _close(
    deps: TurnDeps,
    graph: Graph,
    branch_id: str,
    target: str,
    close: Callable[[Session], side_branch.Closed],
) -> side_branch.Closed:
    """File the closing, or fail the branch when the closing is refused."""
    try:
        return await _transact(deps, close, f"report_{target}")
    except calls.CallError as e:
        logger.warning("Closing a side branch failed", extra={"node": target})
        reason = str(e)[:_NOTE_CAP]
        walk = None
        with contextlib.suppress(calls.CallError):
            walk = await _close_failed(deps, graph, branch_id, reason)
        return side_branch.Closed(reason, walk)


def _failed(reason: str | None) -> dict[str, Any]:
    return {"outcome": "failed", "report": None, "note": reason}


async def _close_failed(
    deps: TurnDeps, graph: Graph, branch_id: str, reason: str
) -> StepWalk | None:
    return await _transact(
        deps,
        lambda db: side_branch.fail_branch(
            db, graph, deps.session_id, branch_id, reason
        ),
        "spawn_fail",
    )


async def _cancel(deps: TurnDeps, graph: Graph, branch_id: str) -> StepWalk | None:
    return await _transact(
        deps,
        lambda db: side_branch.cancel_branch(db, graph, deps.session_id, branch_id),
        "spawn_cancel",
    )
