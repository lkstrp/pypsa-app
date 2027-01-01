"""Spawn tools and side branches, driven over the `spawn` fixture graph."""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from pydantic_ai import RunContext  # noqa: TC002 resolved at runtime by the tool schema
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from pydantic_ai.toolsets import FunctionToolset
from sqlalchemy import select

from contextgraph import Engine, InMemoryStore, NodeKind, Outcome, load_graph
from pypsa_app.backend.agent import effects, spawn
from pypsa_app.backend.agent.deps import halt_turn
from pypsa_app.backend.agent.events import TreeBudget
from pypsa_app.backend.agent.loop import GENERIC_FAILURE, turn_deps
from pypsa_app.backend.agent.runner import ModelRunner, build_runners
from pypsa_app.backend.models import AgentMessage, AgentRun, MessageStatus
from pypsa_app.backend.schemas.agent import (
    CallTarget,
    GraphNode,
)
from pypsa_app.backend.schemas.agent import ToolCallPart as WireToolCall
from pypsa_app.backend.services.assistant.graph_store import (
    DbSessionStore,
    MessageThreads,
)
from pypsa_app.backend.services.assistant.turn_sink import (
    Failed,
    NewPart,
    ToolResult,
)
from tests.support.agent import branch_reports, make_turn, of, tool_calls
from tests.support.agent_llm import patch_build_model, seed_agent_models
from tests.support.agent_monitors import add_session
from tests.support.credit import OVERDRAWN, add_credit, pay_call
from tests.support.settings import settings_override
from tests.support.users import add_project, add_user

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable

    from sqlalchemy.orm import Session

    from contextgraph import Graph
    from pypsa_app.backend.agent.deps import TurnDeps
    from pypsa_app.backend.services.assistant.turn_input import TurnInput
    from pypsa_app.backend.services.assistant.turn_types import ModelConfig

FIXTURE = Path(__file__).parents[2] / "fixtures" / "graph" / "spawn"
CHAT_MODEL = "test"
HELPER_MODEL = "helper-model"
RAISED = "RAISED-TEXT-c3f9"


class Probe:
    """What the scripted helper does and what the fakes observed."""

    def __init__(self) -> None:
        self.helper = "answer"  # answer | wrong_type | loop
        self.fan = 1
        self.available = True
        self.inside = 0
        self.peak = 0
        self.full = asyncio.Event()
        self.hold = asyncio.Event()
        self.entered = asyncio.Event()
        self.hold_forever = False
        self.helper_firsts: list[list[ModelMessage]] = []
        self.chat_tools: list[set[str]] = []
        self.models: list[str] = []
        self.note: str | None = "mind the gap"
        self.hooked: list[tuple[str, bool]] = []
        self.hook_holds = False
        self.in_hook = asyncio.Event()
        self.in_report: Callable[[], None] | None = None
        self.halts = False
        self.looks = 0
        self.on_helper: Callable[[], None] | None = None
        self.helper_calls = 0


PROBE = Probe()


@pytest.fixture(autouse=True)
def probe() -> Probe:
    global PROBE
    PROBE = Probe()
    return PROBE


async def look(ctx: RunContext[Any], where: str) -> str:
    PROBE.looks += 1
    if PROBE.halts:
        halt_turn(ctx.deps, "the run")
    PROBE.inside += 1
    PROBE.peak = max(PROBE.peak, PROBE.inside)
    PROBE.entered.set()
    try:
        if PROBE.hold_forever:
            await PROBE.hold.wait()
        if PROBE.fan > 1:
            if PROBE.inside >= spawn_limit():
                PROBE.full.set()
            async with asyncio.timeout(10):
                await PROBE.full.wait()
    finally:
        PROBE.inside -= 1
    return f"saw {where}"


def spawn_limit() -> int:
    from pypsa_app.backend.agent.events import MAX_CONCURRENT_SPAWNS

    return MAX_CONCURRENT_SPAWNS


_toolset: FunctionToolset[Any] = FunctionToolset(id="look")
effects.tool(_toolset, touches=frozenset())(look)


async def on_report(
    deps: Any,
    step_id: str,
    report: Any,
    partial: bool,  # noqa: FBT001 the hook contract is positional
) -> None:
    del deps
    PROBE.hooked.append((step_id, partial))
    if PROBE.in_report is not None:
        PROBE.in_report()
    if PROBE.hook_holds:
        PROBE.in_hook.set()
        await PROBE.hold.wait()


FAMILY = SimpleNamespace(
    toolset=_toolset,
    on_report=on_report,
    available=lambda deps: PROBE.available,
    instructions=lambda ctx: None,
)
TREE = SimpleNamespace(family_ids=frozenset({"look"}))


def _returns(messages: list[ModelMessage]) -> int:
    return sum(isinstance(p, ToolReturnPart) for m in messages for p in m.parts)


def _winding_down(messages: list[ModelMessage]) -> bool:
    return any(
        isinstance(p, UserPromptPart) and spawn.SALVAGE_ASK in str(p.content)
        for m in messages
        for p in m.parts
    )


def _helper(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    PROBE.helper_calls += 1
    if PROBE.on_helper is not None:
        PROBE.on_helper()
    if len(messages) == 1:
        PROBE.helper_firsts.append(list(messages))
    out = info.output_tools[0].name
    if PROBE.helper == "raise":
        raise RuntimeError(RAISED)
    if _winding_down(messages):
        return ModelResponse(parts=[ToolCallPart(out, {"answer": "partial"})])
    if PROBE.helper == "loop" or _returns(messages) == 0:
        return ModelResponse(parts=[ToolCallPart("look", {"where": "here"})])
    answer: Any = 5 if PROBE.helper == "wrong_type" else "found it"
    return ModelResponse(
        parts=[ToolCallPart(out, {"answer": answer, "sources": ["a", "b"]})]
    )


def _chat(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    PROBE.chat_tools.append({t.name for t in info.function_tools})
    if PROBE.fan == 0:
        return ModelResponse(parts=[TextPart("no call")])
    if _returns(messages) < PROBE.fan and not any(
        isinstance(p, ToolReturnPart) for p in messages[-1].parts
    ):
        args: dict[str, Any] = {"topic": "x"}
        if PROBE.note:
            args["note"] = PROBE.note
        calls = [ToolCallPart("helper", args) for _ in range(PROBE.fan)]
        return ModelResponse(parts=calls)
    last = messages[-1]
    assert isinstance(last, ModelRequest)
    seen = [p.content for p in last.parts if isinstance(p, ToolReturnPart)]
    return ModelResponse(parts=[TextPart(f"chat got {json.dumps(seen[0])}")])


def _streamed(
    script: Callable[[list[ModelMessage], AgentInfo], ModelResponse],
) -> FunctionModel:
    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        response = script(messages, info)
        deltas: dict[int, DeltaToolCall] = {}
        for index, part in enumerate(response.parts):
            if isinstance(part, TextPart):
                yield part.content
            elif isinstance(part, ToolCallPart):
                deltas[index] = DeltaToolCall(
                    name=part.tool_name, json_args=json.dumps(part.args)
                )
        if deltas:
            yield deltas

    return FunctionModel(stream_function=stream)


def _models(config: ModelConfig) -> FunctionModel:
    PROBE.models.append(config.model)
    return _streamed(_chat if config.model == CHAT_MODEL else _helper)


class World:
    def __init__(self, db: Session, graph: Graph, monkeypatch: pytest.MonkeyPatch):
        settings_override(
            mode="server",
            agent={
                "llm_api_key": "sk-test",
                "model_tiers": {"standard": CHAT_MODEL, "fast": HELPER_MODEL},
            },
        )
        seed_agent_models(db, CHAT_MODEL, HELPER_MODEL, "other-model")
        patch_build_model(monkeypatch, _models)
        self.db = db
        self.graph = graph
        user = add_user(db)
        project = add_project(db, user)
        self.row = add_session(db, user, project)
        self.row.graph_state = (
            Engine(graph, InMemoryStore())
            .start("chat", session_id=str(self.row.id))
            .state.model_dump(mode="json")
        )
        self.message = AgentMessage(
            session_id=self.row.id, role="assistant", parts={}, step_id="s1"
        )
        db.add(self.message)
        db.commit()
        self.turn: TurnInput = make_turn(
            session_id=self.row.id,
            message_id=self.message.id,
            user_id=user.id,
            project_id=project.id,
            prompt="go",
        )
        self.deps: TurnDeps = turn_deps(self.turn, None)
        built = build_runners(graph, families=(FAMILY,), tree=TREE)
        runner = built[NodeKind.INTERACTIVE]
        assert isinstance(runner, ModelRunner)
        self.runner = runner

    async def run(self) -> list[Any]:
        return [s async for s in self.runner.run(self.turn, self.deps)]

    def engine_session(self) -> Any:
        self.db.expire_all()
        engine = Engine(
            self.graph, DbSessionStore(self.db), threads=MessageThreads(self.db)
        )
        return engine.open(str(self.row.id))


@pytest.fixture
def world(engine_db: Session, monkeypatch: pytest.MonkeyPatch) -> World:
    return World(engine_db, load_graph(FIXTURE), monkeypatch)


async def test_the_helper_runs_tagged_and_its_report_is_the_tool_result(
    world: World,
) -> None:
    events = await world.run()

    tagged = [
        e.part
        for e in of(events, NewPart)
        if isinstance(e.part, WireToolCall) and e.part.agent == "helper"
    ]
    assert [(p.name, p.agent) for p in tagged] == [("look", "helper")]
    outer = next(
        e.part
        for e in of(events, NewPart)
        if isinstance(e.part, WireToolCall) and e.part.name == "helper"
    )
    assert tagged[0].parent_id == outer.id
    assert outer.agent is None
    history = next(s for s in events if s.__class__.__name__ == "History")
    assert '\\"outcome\\": \\"done\\"' in json.dumps(history.messages)
    assert '\\"answer\\": \\"found it\\"' in json.dumps(history.messages)


async def test_a_spawn_call_names_its_target_and_its_report_follows_the_result(
    world: World,
) -> None:
    events = await world.run()

    outer, inner = tool_calls(events)
    node = GraphNode(id="helper", title=None)
    assert outer.target == CallTarget(edge="spawn", node=node)
    assert inner.target is None
    (part,) = branch_reports(events)
    assert (part.call_id, part.node, part.outcome) == (outer.id, node, "reported")
    assert not part.partial
    at = next(
        i for i, e in enumerate(events) if isinstance(e, NewPart) and e.part == part
    )
    result = events[at - 1]
    assert isinstance(result, ToolResult)
    assert result.id == outer.id
    assert events.index(NewPart(inner)) < at


async def test_the_side_row_holds_the_transcript_and_the_brief_stands_alone(
    world: World,
) -> None:
    await world.run()

    session = world.engine_session()
    (report,) = session.step("s1").reports
    assert report.outcome is Outcome.DONE
    assert report.fields == {"answer": "found it", "sources": ["a", "b"]}
    child = report.step_id
    rows = world.db.scalars(
        select(AgentMessage).where(AgentMessage.step_id == child)
    ).all()
    (row,) = rows
    assert row.role == "assistant"
    assert row.status is MessageStatus.COMPLETE
    assert row.input_tokens is None
    assert json.dumps(row.model_messages).count("found it") >= 1
    assert all(m.get("instructions") is None for m in row.model_messages)
    (first,) = PROBE.helper_firsts
    (request,) = first
    assert isinstance(request, ModelRequest)
    (prompt,) = request.parts
    assert isinstance(prompt, UserPromptPart)
    assert prompt.content == '{"topic": "x", "depth": 1}\n\nmind the gap'
    run = world.db.scalars(select(AgentRun)).one()
    assert (run.agent, run.status, run.call_id) == ("helper", "succeeded", "b1")
    assert PROBE.hooked == [(child, False)]
    assert run.input == {"fields": {"topic": "x", "depth": 1}, "note": "mind the gap"}
    assert run.output == {"answer": "found it", "sources": ["a", "b"]}
    assert PROBE.hooked == [(row.step_id, False)]


async def test_a_wrong_typed_report_is_a_failed_report_and_chat_answers(
    world: World,
) -> None:
    PROBE.helper = "wrong_type"

    events = await world.run()

    assert not of(events, Failed)
    (report,) = world.engine_session().step("s1").reports
    assert report.outcome is Outcome.FAILED
    (part,) = branch_reports(events)
    assert part.outcome == "failed"
    assert report.note not in part.summary
    assert world.db.scalars(select(AgentRun)).one().status == "failed"
    history = next(s for s in events if s.__class__.__name__ == "History")
    assert "failed" in json.dumps(history.messages)


def _raise_in_report() -> None:
    raise RuntimeError(RAISED)


@pytest.mark.parametrize(
    ("helper", "in_report", "note", "warning"),
    [
        ("raise", None, GENERIC_FAILURE, "Spawned node failed"),
        (
            "ok",
            _raise_in_report,
            "the report could not be processed",
            "Report hook failed",
        ),
    ],
    ids=["child", "hook"],
)
async def test_a_raised_exception_reaches_the_log_only(
    world: World,
    caplog: pytest.LogCaptureFixture,
    helper: str,
    in_report: Callable[[], None] | None,
    note: str,
    warning: str,
) -> None:
    PROBE.helper = helper
    PROBE.in_report = in_report

    events = await world.run()

    history = next(s for s in events if s.__class__.__name__ == "History")
    assert note in json.dumps(history.messages)
    assert RAISED not in json.dumps(history.messages)
    assert RAISED not in repr(events)
    assert world.db.scalars(select(AgentRun)).one().error == note
    assert warning in caplog.text
    assert RAISED in caplog.text


async def test_the_request_limit_leads_to_a_salvaged_report(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    PROBE.helper = "loop"
    monkeypatch.setattr(spawn, "SIDE_REQUEST_LIMIT", 2)

    events = await world.run()

    (part,) = branch_reports(events)
    assert (part.outcome, part.partial) == ("reported", True)
    (report,) = world.engine_session().step("s1").reports
    assert report.outcome is Outcome.DONE
    assert report.note == "cut short by the request budget"
    assert report.fields["answer"] == "partial"
    assert [partial for _, partial in PROBE.hooked] == [True]


async def test_a_halt_in_the_child_salvages_its_report_at_once(
    world: World,
) -> None:
    PROBE.helper = "loop"
    PROBE.halts = True

    await world.run()

    assert PROBE.looks == 1
    (report,) = world.engine_session().step("s1").reports
    assert report.outcome is Outcome.DONE
    assert report.note == "cut short while waiting on the run"
    assert report.fields["answer"] == "partial"
    assert [partial for _, partial in PROBE.hooked] == [True]


async def test_an_exhausted_tree_budget_fails_the_turn_and_the_branch(
    world: World,
) -> None:
    world.deps.budget = TreeBudget(limit=2)

    events = await world.run()

    (failed,) = of(events, Failed)
    assert failed.failure.kind == "budget"
    assert branch_reports(events) == []
    assert "Request budget of 2" in failed.failure.message
    (report,) = world.engine_session().step("s1").reports
    assert report.outcome is Outcome.FAILED
    run = world.db.scalars(select(AgentRun)).one()
    assert (run.agent, run.status) == ("helper", "failed")
    row = world.db.scalars(
        select(AgentMessage).where(AgentMessage.step_id == report.step_id)
    ).one()
    assert row.status is MessageStatus.ERROR
    assert row.model_messages


async def test_credit_used_up_in_the_child_fails_the_turn_without_a_salvage(
    world: World,
) -> None:
    settings_override(billing={"enabled": True})
    user_id = world.turn.user_id
    add_credit(world.db, user_id)
    PROBE.on_helper = lambda: pay_call(user_id)

    events = await world.run()

    assert PROBE.helper_calls == 1
    assert len(PROBE.chat_tools) == 1
    (failed,) = of(events, Failed)
    assert failed.failure.kind == "budget"
    assert OVERDRAWN in failed.failure.message
    (report,) = world.engine_session().step("s1").reports
    assert report.outcome is Outcome.FAILED
    assert report.note == "credit exhausted"
    run = world.db.scalars(select(AgentRun)).one()
    assert (run.agent, run.status) == ("helper", "failed")
    row = world.db.scalars(
        select(AgentMessage).where(AgentMessage.step_id == report.step_id)
    ).one()
    assert row.status is MessageStatus.ERROR
    assert row.model_messages


async def test_cancelling_the_turn_in_the_report_hook_leaves_a_cancelled_report(
    world: World,
) -> None:
    PROBE.hook_holds = True

    async def drive() -> None:
        async for _ in world.runner.run(world.turn, world.deps):
            pass

    task = asyncio.create_task(drive())
    await asyncio.wait_for(PROBE.in_hook.wait(), 10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    (report,) = world.engine_session().step("s1").reports
    assert report.outcome is Outcome.CANCELLED


async def test_a_refused_close_is_a_failed_report_and_chat_answers(
    world: World,
) -> None:
    def drop_turn_row() -> None:
        # The run row the close files points at the turn's row, so the close fails.
        world.db.delete(world.message)
        world.db.commit()

    PROBE.in_report = drop_turn_row

    events = await world.run()

    assert not of(events, Failed)
    history = next(s for s in events if s.__class__.__name__ == "History")
    assert "report_helper failed" in json.dumps(history.messages)
    (report,) = world.engine_session().step("s1").reports
    assert report.outcome is Outcome.FAILED


async def test_cancelling_the_turn_mid_child_leaves_a_cancelled_report(
    world: World,
) -> None:
    PROBE.hold_forever = True
    events: list[Any] = []

    async def drive() -> None:
        async for signal in world.runner.run(world.turn, world.deps):
            events.append(signal)  # noqa: PERF401 a cancel keeps what arrived

    task = asyncio.create_task(drive())
    await asyncio.wait_for(PROBE.entered.wait(), 10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    (report,) = world.engine_session().step("s1").reports
    assert report.outcome is Outcome.CANCELLED
    assert branch_reports(events) == []
    assert world.db.scalars(select(AgentRun)).all() == []


@pytest.mark.parametrize("available", [True, False], ids=["available", "unavailable"])
async def test_a_family_offers_the_tool_only_while_it_is_available(
    world: World, *, available: bool
) -> None:
    PROBE.available = available
    PROBE.fan = 0

    events = await world.run()

    assert not of(events, Failed)
    assert ("helper" in PROBE.chat_tools[0]) is available


async def test_a_session_override_picks_the_model_else_the_tier(
    world: World,
) -> None:
    await world.run()
    assert PROBE.models.count(HELPER_MODEL) == 1

    PROBE.models.clear()
    world.row.model_overrides = {"helper": "other-model"}
    world.db.commit()
    world.deps = turn_deps(world.turn, None)
    await world.run()
    assert "other-model" in PROBE.models
    assert HELPER_MODEL not in PROBE.models


async def test_at_most_the_concurrency_limit_of_children_run_at_once(
    world: World,
) -> None:
    PROBE.fan = 6
    PROBE.note = None

    await world.run()

    assert PROBE.peak == spawn_limit()
    assert len(world.engine_session().step("s1").reports) == 6


def _copy(tmp_path: Path) -> Path:
    target = tmp_path / "graph"
    shutil.copytree(FIXTURE, target)
    return target


def test_a_spawn_target_without_description_fails_the_build(tmp_path: Path) -> None:
    folder = _copy(tmp_path)
    path = folder / "helper.py"
    path.write_text(
        "\n".join(
            line for line in path.read_text().splitlines() if "description=" not in line
        )
    )

    with pytest.raises(
        spawn.NodeBuildError, match=r"^node 'chat': .*helper.*description"
    ):
        build_runners(load_graph(folder), families=(FAMILY,), tree=TREE)


def test_an_autonomous_node_without_a_report_fails_the_build(tmp_path: Path) -> None:
    folder = _copy(tmp_path)
    (folder / "idle.py").write_text(
        "from contextgraph import Autonomous\nnode = Autonomous(id='idle')\n"
    )
    (folder / "idle.md").write_text("Idle.\n")

    with pytest.raises(spawn.NodeBuildError, match=r"^node 'idle': .*report"):
        build_runners(load_graph(folder), families=(FAMILY,), tree=TREE)


def test_a_spawn_tool_clashing_with_a_family_tool_fails_the_build(
    tmp_path: Path,
) -> None:
    folder = _copy(tmp_path)
    path = folder / "chat.py"
    path.write_text(
        path.read_text().replace("    next=", "    tools=('look',),\n    next=")
    )
    clash = FunctionToolset[Any](id="look")
    clash.add_function(lambda: "x", name="helper")
    family = SimpleNamespace(
        toolset=clash, available=lambda deps: True, instructions=lambda ctx: None
    )

    with pytest.raises(spawn.NodeBuildError, match=r"^node 'chat': .*helper"):
        build_runners(load_graph(folder), families=(family,), tree=TREE)
