"""Next tools, driven over the `next` fixture graph through the turn seam."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from pydantic_ai.messages import (
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    RetryPromptPart,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from contextgraph import Engine, InMemoryStore, NodeKind, StepStatus, load_graph
from pypsa_app.backend.agent.loop import turn_deps
from pypsa_app.backend.agent.next_tools import next_tools
from pypsa_app.backend.agent.runner import ModelRunner, build_runners
from pypsa_app.backend.agent.spawn import NodeBuildError
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import AgentMessage, User, UserStatus
from pypsa_app.backend.schemas.agent import CallTarget, GraphNode
from pypsa_app.backend.schemas.turn import RecordedEntry
from pypsa_app.backend.services.assistant.graph_store import (
    DbSessionStore,
    MessageThreads,
)
from pypsa_app.backend.services.assistant.turn_sink import (
    Failed,
    History,
    TextDelta,
)
from tests.support.agent import make_turn, of, tool_calls
from tests.support.agent_llm import patch_build_model, seed_agent_models
from tests.support.agent_monitors import add_session
from tests.support.settings import settings_override
from tests.support.users import add_project, add_user

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable

    from sqlalchemy.orm import Session

    from contextgraph import Graph
    from pypsa_app.backend.agent.deps import TurnDeps
    from pypsa_app.backend.services.assistant.turn_input import TurnInput

FIXTURE = Path(__file__).parents[2] / "fixtures" / "graph" / "next"
TREE = SimpleNamespace(family_ids=frozenset())


class Probe:
    """What the scripted model does, and what its requests offered."""

    def __init__(self) -> None:
        self.plan: list[tuple[str, dict[str, Any]]] = []
        self.requests: list[list[ModelMessage]] = []
        self.tools: list[set[str]] = []
        self.schemas: list[dict[str, Any]] = []
        self.on_request: Callable[[], None] | None = None


PROBE = Probe()


@pytest.fixture(autouse=True)
def probe() -> Probe:
    global PROBE
    PROBE = Probe()
    return PROBE


def _script(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    PROBE.requests.append(list(messages))
    PROBE.tools.append({t.name for t in info.function_tools})
    PROBE.schemas.append(
        {t.name: t.parameters_json_schema for t in info.function_tools}
    )
    if PROBE.on_request is not None:
        PROBE.on_request()
    step = len(PROBE.requests) - 1
    if step < len(PROBE.plan):
        name, args = PROBE.plan[step]
        return ModelResponse(parts=[ToolCallPart(name, args)])
    return ModelResponse(parts=[TextPart("done")])


def _model(config: Any) -> FunctionModel:
    del config

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        response = _script(messages, info)
        for index, part in enumerate(response.parts):
            if isinstance(part, TextPart):
                yield part.content
            elif isinstance(part, ToolCallPart):
                yield {
                    index: DeltaToolCall(
                        name=part.tool_name, json_args=json.dumps(part.args)
                    )
                }

    return FunctionModel(stream_function=stream)


class World:
    def __init__(self, db: Session, graph: Graph, monkeypatch: pytest.MonkeyPatch):
        settings_override(
            mode="server",
            agent={"llm_api_key": "sk-test", "model_tiers": {"standard": "test"}},
        )
        seed_agent_models(db, "test")
        patch_build_model(monkeypatch, _model)
        self.db = db
        self.graph = graph
        self.user = add_user(db)
        self.project = add_project(db, self.user)
        self.row = add_session(db, self.user, self.project)
        self.row.graph_state = (
            Engine(graph, InMemoryStore())
            .start("a", session_id=str(self.row.id))
            .state.model_dump(mode="json")
        )
        db.commit()
        runner = build_runners(graph, families=(), tree=TREE)[NodeKind.INTERACTIVE]
        assert isinstance(runner, ModelRunner)
        self.runner = runner

    def session(self) -> Any:
        self.db.expire_all()
        engine = Engine(
            self.graph, DbSessionStore(self.db), threads=MessageThreads(self.db)
        )
        return engine.open(str(self.row.id))

    def turn(self, step_id: str = "s1", node_id: str = "a", **fields: Any) -> TurnInput:
        message = AgentMessage(
            session_id=self.row.id, role="assistant", parts={}, step_id=step_id
        )
        self.db.add(message)
        self.db.commit()
        return make_turn(
            session_id=self.row.id,
            message_id=message.id,
            user_id=self.user.id,
            project_id=self.project.id,
            step_id=step_id,
            node_id=node_id,
            **fields,
        )

    async def run(self, turn: TurnInput) -> list[Any]:
        deps: TurnDeps = turn_deps(turn, None)
        return [s async for s in self.runner.run(turn, deps)]


@pytest.fixture
def world(engine_db: Session, monkeypatch: pytest.MonkeyPatch) -> World:
    return World(engine_db, load_graph(FIXTURE), monkeypatch)


def _retries(messages: list[ModelMessage]) -> list[str]:
    return [
        str(p.content)
        for m in messages
        if isinstance(m, ModelRequest)
        for p in m.parts
        if isinstance(p, RetryPromptPart)
    ]


async def test_taking_b_ends_the_turn_on_a_b_step_that_received_the_fields(
    world: World,
) -> None:
    PROBE.plan = [("b", {"topic": "wind", "note": "start here"})]

    events = await world.run(world.turn())

    assert len(PROBE.requests) == 1
    assert of(events, TextDelta) == []
    (call,) = tool_calls(events)
    node = GraphNode(id="b", title="Second")
    assert call.target == CallTarget(edge="next", node=node)
    session = world.session()
    holder = session.holder()
    step = session.step(holder)
    assert step.node_id == "b"
    assert step.status is StepStatus.ACTIVE
    assert step.received.fields == {"topic": "wind"}
    assert step.received.note == "start here"
    assert session.step("s1").status is StepStatus.CLOSED


async def test_a_fields_mismatch_is_a_retry_and_the_step_stays(world: World) -> None:
    PROBE.plan = [("b", {"topic": 5})]

    await world.run(world.turn())

    assert world.session().holder() == "s1"
    assert len(PROBE.requests) == 2
    assert len(_retries(PROBE.requests[1])) == 1
    assert "topic" in _retries(PROBE.requests[1])[0]


async def test_a_false_condition_is_a_retry_naming_it(world: World) -> None:
    PROBE.plan = [("a", {})]

    await world.run(world.turn())

    assert world.session().holder() == "s1"
    (retry,) = _retries(PROBE.requests[1])
    assert "condition of the edge to a is false" in retry


async def test_two_refusals_of_one_tool_in_a_turn_do_not_fail_it(
    world: World,
) -> None:
    PROBE.plan = [("a", {}), ("a", {}), ("b", {"topic": "wind"})]

    events = await world.run(world.turn())

    assert of(events, Failed) == []
    assert len(PROBE.requests) == 3
    assert world.session().step(world.session().holder()).node_id == "b"


async def test_a_failed_write_is_a_retry_not_a_failed_turn(world: World) -> None:
    def disable_user() -> None:
        with new_session() as db:
            user = db.get(User, world.user.id)
            assert user is not None
            user.status = UserStatus.DISABLED
            db.commit()

    PROBE.on_request = disable_user
    PROBE.plan = [("b", {"topic": "wind"})]

    events = await world.run(world.turn())

    assert of(events, Failed) == []
    assert world.session().holder() == "s1"
    (retry,) = _retries(PROBE.requests[1])
    assert "disabled" in retry.lower()


async def test_the_tool_set_is_the_same_on_every_request(world: World) -> None:
    PROBE.plan = [("b", {}), ("a", {}), ("b", {"topic": "x"})]

    await world.run(world.turn())

    assert len(PROBE.tools) == 3
    assert PROBE.tools[0] == {"a", "b"}
    assert all(tools == PROBE.tools[0] for tools in PROBE.tools)


async def test_the_b_step_instructions_carry_the_handover(world: World) -> None:
    session = world.session()
    session.take_next("s1", "b", {"topic": "wind"}, "look at the north sea")
    PROBE.plan = []

    await world.run(
        world.turn(
            step_id="s2",
            node_id="b",
            received={"topic": "wind"},
            received_note="look at the north sea",
        )
    )

    first = PROBE.requests[0][0]
    assert isinstance(first, ModelRequest)
    assert first.instructions is not None
    assert '"topic": "wind"' in first.instructions
    assert "look at the north sea" in first.instructions
    assert first.instructions.index("Second node prose.") < first.instructions.index(
        '"topic": "wind"'
    )


@pytest.mark.parametrize(
    "turn_fields",
    [
        pytest.param({}, id="empty"),
        pytest.param({"received": {"topic": None}}, id="only-null-fields"),
    ],
)
async def test_a_handover_without_fields_renders_nothing(
    world: World, turn_fields: dict[str, Any]
) -> None:
    await world.run(world.turn(**turn_fields))

    first = PROBE.requests[0][0]
    assert isinstance(first, ModelRequest)
    assert first.instructions is not None
    assert "You were handed this" not in first.instructions


async def test_a_handover_drops_its_null_fields(world: World) -> None:
    await world.run(
        world.turn(step_id="s2", node_id="b", received={"topic": "wind", "x": None})
    )

    first = PROBE.requests[0][0]
    assert isinstance(first, ModelRequest)
    assert first.instructions is not None
    assert '"topic": "wind"' in first.instructions
    assert '"x"' not in first.instructions


def test_a_next_target_without_a_description_is_refused(tmp_path: Path) -> None:
    for name in ("a", "b"):
        (tmp_path / f"{name}.md").write_text(f"{name} prose\n")
    (tmp_path / "a.py").write_text(
        "from contextgraph import Interactive, Next\n"
        "node = Interactive(id='a', entry=True, next=(Next('b'),))\n"
    )
    (tmp_path / "b.py").write_text(
        "from contextgraph import Interactive, Next\n"
        "node = Interactive(id='b', next=(Next('b'),))\n"
    )
    graph = load_graph(tmp_path)

    with pytest.raises(NodeBuildError, match="no description"):
        next_tools(graph, "a")


async def test_a_moved_turn_stores_a_history_a_later_turn_can_replay(
    world: World,
) -> None:
    PROBE.plan = [("b", {"topic": "wind"})]
    events = await world.run(world.turn())
    (stored,) = of(events, History)

    messages = ModelMessagesTypeAdapter.validate_python(stored.messages)
    calls = {
        p.tool_call_id for m in messages for p in m.parts if isinstance(p, ToolCallPart)
    }
    returns = {
        p.tool_call_id
        for m in messages
        for p in m.parts
        if isinstance(p, ToolReturnPart)
    }
    assert calls
    assert calls == returns

    PROBE.plan = []
    again = await world.run(
        replace(
            world.turn(),
            prompt="and now?",
            history=[RecordedEntry(messages=stored.messages)],
        )
    )
    assert not of(again, Failed)


WATCH_FIXTURE = Path(__file__).parents[2] / "fixtures" / "graph" / "watch_next"


@pytest.fixture
def watch_world(engine_db: Session, monkeypatch: pytest.MonkeyPatch) -> World:
    return World(engine_db, load_graph(WATCH_FIXTURE), monkeypatch)


def _watch(world: World, monitor_id: str = "m1") -> str:
    return world.session().spawn("s1", "watch", {"monitor_id": monitor_id})


async def test_a_handover_passes_every_open_watch_into_a_tuple_field(
    watch_world: World,
) -> None:
    world = watch_world
    first, second = _watch(world, "m1"), _watch(world, "m2")
    PROBE.plan = [("b", {"topic": "wind"})]

    await world.run(world.turn())

    session = world.session()
    holder = session.holder()
    assert session.step(holder).node_id == "b"
    assert session.step(holder).received.fields["watches"] == [first, second]
    assert session.branch(first).holder_id == holder
    assert session.branch(second).holder_id == holder
    assert session.branch(first).report is None


async def test_a_single_handle_field_gets_the_newest_open_watch(
    watch_world: World,
) -> None:
    world = watch_world
    _watch(world, "m1")
    newest = _watch(world, "m2")
    PROBE.plan = [("c", {})]

    await world.run(world.turn())

    session = world.session()
    assert session.step(session.holder()).received.fields["latest"] == newest


async def test_a_handover_without_an_open_watch_leaves_the_fields_empty(
    watch_world: World,
) -> None:
    PROBE.plan = [("b", {})]

    await watch_world.run(watch_world.turn())

    session = watch_world.session()
    assert session.step(session.holder()).received.fields["watches"] == []


async def test_the_model_sees_no_watches_property(watch_world: World) -> None:
    _watch(watch_world)
    PROBE.plan = [("b", {})]

    await watch_world.run(watch_world.turn())

    assert PROBE.tools[0] == {"b", "c"}
    assert set(PROBE.schemas[0]["b"]["properties"]) == {"topic", "note"}
    assert set(PROBE.schemas[0]["c"]["properties"]) == {"note"}
