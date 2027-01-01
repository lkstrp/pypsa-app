"""The model runner: one pydantic-ai agent per graph node, built at boot.

The runner is the only layer that touches pydantic-ai agents. A node's `tools`
are family ids, mapped here through `FAMILIES`.
"""

import asyncio
import contextlib
import logging
from collections.abc import AsyncGenerator, Mapping, Sequence
from functools import cache
from typing import Any, Protocol

from opentelemetry.trace import Span
from pydantic_ai import Agent, AgentRun
from pydantic_ai.exceptions import ModelHTTPError, UsageLimitExceeded
from pydantic_ai.messages import (
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelResponse,
    TextPart,
)
from pydantic_ai.toolsets import CombinedToolset
from pydantic_ai.usage import UsageLimits

from contextgraph import Autonomous, Graph, Interactive, Job, NodeKind
from pypsa_app.backend.agent import ask_tools, calls, model
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.events import (
    StreamEnd,
    TreeStopped,
    stream_nodes,
)
from pypsa_app.backend.agent.instructions import (
    received_instructions,
    writing_instructions,
)
from pypsa_app.backend.agent.loop import (
    failure_message,
    strip_instructions,
    to_history,
)
from pypsa_app.backend.agent.next_tools import next_tools
from pypsa_app.backend.agent.primary import (
    FAMILIES,
    SHARED_INSTRUCTIONS,
    gate,
)
from pypsa_app.backend.agent.spawn import NodeBuildError, spawn_tools
from pypsa_app.backend.agent.tree import TREE, Tree, TreeError
from pypsa_app.backend.observability import telemetry
from pypsa_app.backend.schemas.agent import MessageFailure
from pypsa_app.backend.schemas.questions import AskPart
from pypsa_app.backend.services.assistant import walk
from pypsa_app.backend.services.assistant.graph import chat_graph
from pypsa_app.backend.services.assistant.job_runner import JobRunner
from pypsa_app.backend.services.assistant.turn_input import TurnInput
from pypsa_app.backend.services.assistant.turn_sink import (
    Failed,
    History,
    NewPart,
    TextDelta,
    TurnSignal,
)
from pypsa_app.backend.settings import settings

logger = logging.getLogger(__name__)


class StepRunner(Protocol):
    """Runs one step of a turn and yields sink signals."""

    def run(self, turn: TurnInput, deps: TurnDeps) -> AsyncGenerator[TurnSignal]: ...


class _StreamClosed(Exception):  # noqa: N818 internal control flow, not an error
    """The consumer closed the turn stream."""


async def _pump(run: AgentRun[Any, Any], deps: TurnDeps) -> None:
    """Feed the run's events onto the turn queue, then the end sentinel."""
    try:
        async for event in stream_nodes(
            run,
            budget=deps.budget,
            user_id=deps.user_id,
            stop=lambda: deps.halt is not None or deps.moved is not None,
        ):
            await deps.events.put(event)
    finally:
        await deps.events.put(StreamEnd.END)


def _halt_tail(run: AgentRun[Any, Any], notice: str) -> list[ModelMessage]:
    """Return the messages that close a halted turn's history.

    The pending request carries the tool returns, which pydantic-ai appends only
    when the next model request runs. The notice answers it.
    """
    tail: list[ModelMessage] = []
    node = run.next_node
    if Agent.is_model_request_node(node):
        tail.append(node.request)
    tail.append(ModelResponse(parts=[TextPart(content=notice)]))
    return tail


def _budget_messages(exc: UsageLimitExceeded) -> tuple[str, str]:
    """Return the reason for the person and the one for logs and traces."""
    if isinstance(exc, TreeStopped):
        return exc.detail, str(exc)
    limit = settings.agent.tool_call_budget
    text = f"Tool-call budget of {limit} exhausted for this turn"
    return text, text


def _families(
    node_id: str, ids: tuple[Any, ...], families: Sequence[Any], tree: Tree
) -> list[Any]:
    by_id = {f.toolset.id: f for f in families}
    picked: list[Any] = []
    seen: dict[str, str] = {}
    for family_id in ids:
        family = by_id.get(family_id) if isinstance(family_id, str) else None
        if family is None:
            msg = f"unknown tool family {family_id!r}"
            raise NodeBuildError(node_id, msg)
        if family_id not in tree.family_ids:
            msg = f"family {family_id!r} has no text in the context tree"
            raise NodeBuildError(node_id, msg)
        for name in family.toolset.tools:
            if name in seen:
                msg = f"tool {name!r} is in both {seen[name]!r} and {family_id!r}"
                raise NodeBuildError(node_id, msg)
            seen[name] = family_id
        picked.append(family)
    return picked


def _build_agent(
    graph: Graph,
    node_id: str,
    families: Sequence[Any],
    tree: Tree,
    agents: Mapping[str, Agent[TurnDeps, Any]],
) -> Agent[TurnDeps, Any]:
    node = graph.node(node_id)
    prose = (graph.prose(node_id) or "").strip()
    if not prose:
        msg = f"a {node.kind} node without prose"
        raise NodeBuildError(node_id, msg)
    all_families = families
    families = _families(node_id, node.tools, families, tree)
    # Only an interactive node writes to the user; an autonomous one fills a report.
    writing = [writing_instructions] if node.kind is NodeKind.INTERACTIVE else []
    instructions = [
        prose,
        *writing,
        received_instructions,
        *(f.instructions for f in families),
        *SHARED_INSTRUCTIONS,
    ]
    held = [f.toolset.filtered(gate(f.available)) for f in families]
    if node.kind is NodeKind.INTERACTIVE:
        spawning = spawn_tools(graph, node_id, all_families, agents)
        taken = {name for f in families for name in f.toolset.tools}
        for name in spawning.tools:
            if name in taken:
                msg = f"spawn tool {name!r} clashes with a family tool"
                raise NodeBuildError(node_id, msg)
        held.append(spawning)
        moving = next_tools(graph, node_id)
        for name in moving.tools:
            if name in taken or name in spawning.tools:
                msg = f"next tool {name!r} clashes with a family or spawn tool"
                raise NodeBuildError(node_id, msg)
        held.append(moving)
    elif graph.spawn_edges(node_id):
        msg = "an autonomous node cannot spawn yet"
        raise NodeBuildError(node_id, msg)
    toolset = CombinedToolset[TurnDeps](held)
    if node.kind is NodeKind.INTERACTIVE:
        return Agent(
            name=node_id,
            deps_type=TurnDeps,
            instructions=instructions,
            output_type=[str, ask_tools.ASK_OUTPUT],
            toolsets=[toolset],
        )
    if node.report is None:
        msg = "an autonomous node without a report"
        raise NodeBuildError(node_id, msg)
    return Agent(
        name=node_id,
        deps_type=TurnDeps,
        instructions=instructions,
        output_type=node.report,
        toolsets=[toolset],
    )


class ModelRunner(StepRunner):
    """Runs model nodes, each on the agent built for it. The model comes per run."""

    def __init__(
        self, agents: Mapping[str, Agent[TurnDeps, Any]], graph: Graph
    ) -> None:
        self.agents = agents
        self.graph = graph

    async def _end_walk(self, span: Span, turn: TurnInput, deps: TurnDeps) -> None:
        """Put on `span` where the turn left the walk, else keep the start walk."""
        ended = deps.walk
        if ended is None:
            try:
                ended = await calls.call(
                    deps,
                    lambda db, access: walk.read_walk(
                        db, access, deps.session_id, deps.step_id, self.graph
                    ),
                    action="read_walk",
                    write=False,
                )
            except calls.CallError:
                logger.warning(
                    "The turn's last walk could not be read",
                    extra={"message_id": str(turn.message_id)},
                    exc_info=True,
                )
                return
        telemetry.set_walk(span, ended)

    async def run(self, turn: TurnInput, deps: TurnDeps) -> AsyncGenerator[TurnSignal]:
        """Run one turn, yielding sink signals."""
        telemetry.configure()
        with telemetry.turn_span(
            str(turn.session_id),
            str(turn.message_id),
            turn.user_id,
            turn.project_id,
            prompt_kind=turn.prompt_kind,
            answers=turn.answers,
            own_words=turn.own_words,
            walk=turn.walk,
        ) as span:
            try:
                built = model.build_model(turn.model)
                history = to_history(turn.history)
                budget_message: str | None = None
                async with self.agents[turn.node_id].iter(
                    turn.prompt,
                    deps=deps,
                    model=built,
                    message_history=history,
                    usage_limits=UsageLimits(
                        tool_calls_limit=settings.agent.tool_call_budget,
                        # The tree budget is the only request cap across delegations.
                        request_limit=None,
                    ),
                ) as run:
                    pump = asyncio.create_task(_pump(run, deps))
                    try:
                        while (item := await deps.events.get()) is not StreamEnd.END:
                            yield item
                        await pump
                    except GeneratorExit:
                        # `iter` awaits while unwinding, which GeneratorExit cannot do.
                        raise _StreamClosed from None
                    except UsageLimitExceeded as exc:
                        budget_message, logged = _budget_messages(exc)
                        telemetry.record_budget_stop(span, logged)
                        logger.warning(
                            "Turn hit a request budget",
                            extra={
                                "message_id": str(turn.message_id),
                                "budget": logged,
                            },
                        )
                    finally:
                        # Closing the stream cancels the run and its tool tasks.
                        pump.cancel()
                        await asyncio.gather(pump, return_exceptions=True)
                result = run.result
                if (
                    budget_message is None
                    and result is not None
                    and isinstance(result.output, AskPart)
                ):
                    yield NewPart(result.output)
                messages = run.new_messages()
                if result is None and budget_message is None and deps.halt is not None:
                    notice = TREE.render("halt", reason=deps.halt)
                    yield TextDelta(notice)
                    messages = [*messages, *_halt_tail(run, notice)]
                elif deps.moved is not None and Agent.is_model_request_node(
                    run.next_node
                ):
                    # The pending request carries the Next tool's return.
                    messages = [*messages, run.next_node.request]
                # Stored history drops instructions, pydantic-ai sends the current ones.
                yield History(
                    ModelMessagesTypeAdapter.dump_python(
                        strip_instructions(messages), mode="json"
                    )
                )
                if budget_message is not None:
                    yield Failed(MessageFailure(kind="budget", message=budget_message))
            except _StreamClosed:
                return
            except Exception as e:
                logger.exception(
                    "Turn failed",
                    extra={"message_id": str(turn.message_id)},
                )
                telemetry.record_error(span, e)
                yield Failed(
                    MessageFailure(
                        kind="provider",
                        message=failure_message(e),
                        status=e.status_code if isinstance(e, ModelHTTPError) else None,
                    )
                )
            finally:
                if telemetry.enabled():
                    await self._end_walk(span, turn, deps)


def _check_family_texts(families: Sequence[Any], tree: Tree) -> None:
    """Every family has a text file and every text file a family."""
    ids = {f.toolset.id for f in families}
    if ids == tree.family_ids:
        return
    msg = (
        "the families differ from the context tree's families/: "
        f"families without a file {sorted(ids - tree.family_ids)}, "
        f"files without a family {sorted(tree.family_ids - ids)}"
    )
    raise TreeError(msg)


def build_runners(
    graph: Graph,
    families: Sequence[Any] = FAMILIES,
    tree: Tree = TREE,
) -> dict[NodeKind, StepRunner | JobRunner]:
    """Build an agent for every model node of `graph`, failing on a broken one.

    `families` and `tree` default to the app's own, tests pass their own.
    """
    agents: dict[str, Agent[TurnDeps, Any]] = {}
    for node_id in sorted(graph.ids):
        node = graph.node(node_id)
        if isinstance(node, Interactive | Autonomous):
            agents[node_id] = _build_agent(graph, node_id, families, tree, agents)
        elif isinstance(node, Job) and not callable(node.run):
            msg = "a job node's run is not callable"
            raise NodeBuildError(node_id, msg)
    _check_family_texts(families, tree)
    runner = ModelRunner(agents, graph)
    return {
        NodeKind.INTERACTIVE: runner,
        NodeKind.AUTONOMOUS: runner,
        NodeKind.JOB: JobRunner(graph),
    }


@cache
def runners() -> dict[NodeKind, StepRunner | JobRunner]:
    """Return the chat graph's runners, built once per process."""
    return build_runners(chat_graph())


def runner_for(node_id: str) -> StepRunner:
    """Return the turn runner of the model node `node_id`."""
    runner = runners()[chat_graph().kind(node_id)]
    if isinstance(runner, JobRunner):
        msg = f"node '{node_id}' is a job, which has no turn"
        raise TypeError(msg)
    return runner


async def turn_events(turn: TurnInput, deps: TurnDeps) -> AsyncGenerator[TurnSignal]:
    """Run one turn on its node's runner, yielding sink signals."""
    async with contextlib.aclosing(runner_for(turn.node_id).run(turn, deps)) as signals:
        async for signal in signals:
            yield signal
