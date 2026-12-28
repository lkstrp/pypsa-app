"""Next tools: each `Next` edge of an interactive node is one tool that takes it."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.tools import Tool
from pydantic_ai.toolsets import FunctionToolset

from contextgraph import Refused
from contextgraph.nodes import handle_fields
from pypsa_app.backend.agent import calls
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.spawn import NodeBuildError, edge_args_schema
from pypsa_app.backend.observability import telemetry
from pypsa_app.backend.schemas.agent import CallTarget, GraphNode
from pypsa_app.backend.services.assistant import side_branch, walk
from pypsa_app.backend.services.assistant.graph import chat_engine
from pypsa_app.backend.services.study.leftovers import record_leftovers

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from contextgraph import Graph
    from contextgraph.session import Session as GraphSession
    from contextgraph.state import Branch
    from pypsa_app.backend.observability.telemetry import StepWalk

MAX_RETRIES = 5

logger = logging.getLogger(__name__)


def next_tools(graph: Graph, node_id: str) -> FunctionToolset[TurnDeps]:
    """Return the toolset holding one tool per `Next` edge of `node_id`.

    A tool is named by its target and described by the target's `description`.
    Taking it closes the step and ends the turn. A refusal is a retry prompt,
    and pydantic-ai counts a tool's retries until it succeeds, so the cap is
    raised to let the model be refused more than once in a turn.
    """
    toolset: FunctionToolset[TurnDeps] = FunctionToolset(
        id=f"next:{node_id}", max_retries=MAX_RETRIES
    )
    for edge in graph.next_edges(node_id):
        target = graph.node(edge.target)
        if not target.description.strip():
            msg = f"next target '{target.id}' has no description"
            raise NodeBuildError(node_id, msg)
        if target.id in toolset.tools:
            msg = f"two next edges to '{target.id}'"
            raise NodeBuildError(node_id, msg)
        toolset.add_tool(_tool(graph, node_id, target.id))
    return toolset


def _held(session: GraphSession, step_id: str) -> list[Branch]:
    """Return the open non-blocking branches `step_id` holds."""
    return [
        b
        for b in session.state.branches.values()
        if b.holder_id == step_id and not b.blocking and b.report is None
    ]


def _held_handles(
    session: GraphSession, graph: Graph, step_id: str, target: str
) -> dict[str, str | tuple[str, ...]]:
    """Return the step's open branches for each handle field of `target`.

    The model never passes handles, so the handover carries every open branch
    the step holds whose report has the field's shape: all of them for a tuple
    field, the newest for a single one.
    """
    held = _held(session, step_id)
    fields: dict[str, str | tuple[str, ...]] = {}
    for name, (shape, many) in handle_fields(graph.node(target).accepts).items():
        ids = tuple(
            b.id
            for b in held
            if graph.node(session.step(b.step_ids[0]).node_id).report is shape
        )
        if many:
            fields[name] = ids
        elif ids:
            fields[name] = ids[-1]
    return fields


async def _record_leftovers(deps: TurnDeps) -> None:
    """List the edits already in the checkout, before the change stage makes its own.

    The hand-over is committed, so no failure here may turn it into a retry.
    """
    try:
        await calls.acall(
            deps,
            lambda db, access: record_leftovers(db, access, calls.session_of(db, deps)),
            action="record_leftovers",
        )
    except calls.CallError:
        logger.warning("Listing leftover edits at the hand-over failed", exc_info=True)


def _tool(graph: Graph, node_id: str, target: str) -> Tool[TurnDeps]:
    node = graph.node(target)

    async def call(ctx: RunContext[TurnDeps], **kwargs: Any) -> dict[str, str]:
        deps = ctx.deps
        note = kwargs.pop("note", None)

        def take(db: Session) -> tuple[str | None, StepWalk | None]:
            session = chat_engine(db, graph).open(str(deps.session_id))
            fields = {**kwargs, **_held_handles(session, graph, deps.step_id, target)}
            held = [b.id for b in _held(session, deps.step_id)]
            try:
                session.take_next(deps.step_id, target, fields, note)
            except Refused as e:
                return str(e), None
            for branch_id in held:
                # Still held means carried over, a report means cancelled.
                if session.branch(branch_id).report is not None:
                    walk.record_branch(db, session, graph, branch_id)
            # Read here, so the facts are the ones the edge's condition saw.
            if not telemetry.enabled():
                return None, None
            return None, walk.try_step_walk(db, session, graph, deps.step_id)

        try:
            refusal, taken = await calls.call(
                deps,
                lambda db, _access: side_branch.write_transaction(db, take),
                action=f"next_{target}",
                write=True,
            )
        except calls.CallError as e:
            raise ModelRetry(str(e)) from e
        if refusal is not None:
            raise ModelRetry(refusal)
        deps.moved = target
        deps.walk = taken
        if target == "study_change":
            await _record_leftovers(deps)
        return {"handed_over_to": target}

    tool = Tool[TurnDeps].from_schema(
        call,
        name=target,
        description=node.description.strip(),
        json_schema=edge_args_schema(node_id, target, node.accepts),
        takes_ctx=True,
    )
    led_to = CallTarget(edge="next", node=GraphNode(id=target, title=node.title))
    tool.metadata = {"touches": [], "part": None, "target": led_to.model_dump()}
    return tool
