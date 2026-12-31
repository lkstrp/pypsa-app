"""Next tools, driven over the `next` fixture graph through the turn seam."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from pydantic_ai.messages import (
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelRequest,
    RetryPromptPart,
    ToolCallPart,
    ToolReturnPart,
)

from contextgraph import StepStatus, load_graph
from pypsa_app.backend.agent.next_tools import next_tools
from pypsa_app.backend.agent.spawn import NodeBuildError
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import User, UserStatus
from pypsa_app.backend.schemas.agent import CallTarget, GraphNode
from pypsa_app.backend.services.assistant.turn_sink import (
    Failed,
    History,
    TextDelta,
)
from pypsa_app.backend.services.assistant.turn_types import RecordedEntry
from tests.support.agent import of, tool_calls
from tests.support.next_graph import PROBE, Probe, World

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


FIXTURE = Path(__file__).parents[2] / "fixtures" / "graph" / "next"


@pytest.fixture(autouse=True)
def probe() -> Probe:
    PROBE.reset()
    return PROBE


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
