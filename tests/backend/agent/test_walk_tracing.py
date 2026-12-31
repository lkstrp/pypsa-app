"""The session's walk on turn spans, over the `next` fixture graph."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode
from pydantic_ai.toolsets import FunctionToolset

import contextgraph
from contextgraph import load_graph
from pypsa_app.backend.agent.events import TreeBudget
from pypsa_app.backend.agent.loop import GENERIC_FAILURE, turn_deps
from pypsa_app.backend.agent.runner import FAMILIES
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import AgentModel, User, UserStatus
from pypsa_app.backend.observability import telemetry
from pypsa_app.backend.services.assistant import side_branch
from pypsa_app.backend.services.assistant.graph import (
    chat_engine,
    chat_graph,
    fail_stale_branches,
)
from pypsa_app.backend.services.assistant.graph_definition import graph_hash
from pypsa_app.backend.services.assistant.monitors import arm_by_subject
from pypsa_app.backend.services.assistant.node_models import loaded_definition
from pypsa_app.backend.services.assistant.turn_input import build_turn_input
from pypsa_app.backend.services.assistant.turn_sink import Failed
from pypsa_app.backend.services.assistant.turn_types import ProjectDirInfo
from pypsa_app.backend.services.assistant.walk import step_walk
from runner.calls._runtime import CallSurface
from tests.support.agent import EXEC_CONFIG, of, seed_turn
from tests.support.agent_llm import seed_agent_models
from tests.support.agent_monitors import add_run
from tests.support.fakes.envs import FakeEnvs
from tests.support.fakes.executor import RecordingExecutor
from tests.support.next_graph import PROBE, Probe, World
from tests.support.settings import settings_override
from tests.support.study import GOOD_SPECS, settle_all, study_for
from tests.support.tracing import finished, fresh_telemetry, tracing
from tests.support.users import editor_access

if TYPE_CHECKING:
    from opentelemetry.sdk.trace import ReadableSpan
    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.assistant.turn_input import TurnInput

FIXTURE = Path(__file__).parents[2] / "fixtures" / "graph" / "next"
SPAWN_FIXTURE = Path(__file__).parents[2] / "fixtures" / "graph" / "spawn"
WATCH_FIXTURE = Path(__file__).parents[2] / "fixtures" / "graph" / "watch_next"

PAYLOAD_KEYS = {
    "pypsa_app.received",
    "pypsa_app.received_note",
    "pypsa_app.report",
    "pypsa_app.report_note",
    "pypsa_app.values",
}


@pytest.fixture(autouse=True)
def probe() -> Probe:
    PROBE.reset()
    return PROBE


_fresh_telemetry = pytest.fixture(autouse=True)(fresh_telemetry)


def _turns(exporter: InMemorySpanExporter) -> list[dict[str, Any]]:
    return [dict(s.attributes) for s in finished(exporter) if s.name == "turn"]


@pytest.fixture
def world(engine_db: Session, monkeypatch: pytest.MonkeyPatch) -> World:
    return World(engine_db, load_graph(FIXTURE), monkeypatch)


def _turn(
    world: World, step_id: str = "s1", node_id: str = "a", **fields: Any
) -> TurnInput:
    """A turn carrying the start walk, as `build_turn_input` fills it."""
    start = None
    if telemetry.enabled():
        world.db.expire_all()
        session = chat_engine(world.db, world.graph).open(str(world.row.id))
        start = step_walk(session, world.graph, step_id, gates=True)
    return world.turn(step_id=step_id, node_id=node_id, walk=start, **fields)


async def test_a_handover_closes_the_step_and_the_next_turn_names_it(
    probe: Probe,
    world: World,
) -> None:
    exporter = tracing()
    probe.plan = [("b", {"topic": "wind"})]
    await world.run(_turn(world))
    probe.plan = []

    await world.run(_turn(world, "s2", "b"))

    first, second = _turns(exporter)
    assert first["pypsa_app.step_id"] == "s1"
    assert first["pypsa_app.node_id"] == "a"
    assert first["pypsa_app.branch_id"] == "main"
    assert first["pypsa_app.step_via"] == "start"
    assert first["pypsa_app.step_status"] == "closed"
    assert first["pypsa_app.graph_hash"] == graph_hash(world.graph)
    assert "pypsa_app.step_from" not in first
    assert "pypsa_app.blocking" not in first
    assert second["pypsa_app.step_via"] == "next"
    assert second["pypsa_app.step_from"] == "s1"
    assert second["pypsa_app.step_status"] == "active"
    assert not PAYLOAD_KEYS & (first.keys() | second.keys())


async def test_the_payload_is_exported_at_content(probe: Probe, world: World) -> None:
    exporter = tracing("content")
    probe.plan = [("b", {"topic": "wind", "note": "start here"})]
    await world.run(_turn(world))
    probe.plan = []

    await world.run(_turn(world, "s2", "b"))

    _, second = _turns(exporter)
    assert second["pypsa_app.received"] == '{"topic":"wind"}'
    assert second["pypsa_app.received_note"] == "start here"


def _gated_graph(path: Path) -> Any:
    for name in ("a", "b"):
        (path / f"{name}.md").write_text(f"{name} prose\n")
    (path / "a.py").write_text(
        "from contextgraph import Interactive, Next\n"
        "def ready(view, facts):\n"
        "    return bool(facts['specs_ready'])\n"
        "node = Interactive(id='a', entry=True, facts=('specs_ready',),\n"
        "    next=(Next('b', when=ready),), description='First.')\n"
    )
    (path / "b.py").write_text(
        "from contextgraph import Interactive, Next\n"
        "node = Interactive(id='b', next=(Next('b'),), description='Second.')\n"
    )
    return load_graph(path)


def _counted(monkeypatch: pytest.MonkeyPatch, name: str) -> list[str]:
    """Record the step of each `contextgraph.Session.<name>` call."""
    calls: list[str] = []
    original = getattr(contextgraph.Session, name)

    def spy(self: contextgraph.Session, step_id: str) -> Any:
        calls.append(step_id)
        return original(self, step_id)

    monkeypatch.setattr(contextgraph.Session, name, spy)
    return calls


def _break_walks(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_args: Any) -> None:
        msg = "broken"
        raise RuntimeError(msg)

    monkeypatch.setattr(contextgraph.Session, "entered", broken)


@pytest.mark.parametrize(
    ("ready", "status", "reads"),
    [
        # Start and hand-over, the turn's end reads nothing again.
        pytest.param(True, "closed", 2, id="edge-taken"),
        # Start and turn's end.
        pytest.param(False, "active", 2, id="edge-refused"),
    ],
)
async def test_a_gated_step_carries_the_fact_the_condition_saw(
    probe: Probe,
    engine_db: Session,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    ready: bool,  # noqa: FBT001
    status: str,
    reads: int,
) -> None:
    world = World(engine_db, _gated_graph(tmp_path), monkeypatch)
    if ready:
        settle_all(engine_db, study_for(engine_db, world.row), GOOD_SPECS)
    exporter = tracing()
    facts = _counted(monkeypatch, "facts")
    probe.plan = [("b", {})]

    await world.run(_turn(world))

    (turn,) = _turns(exporter)
    assert turn["pypsa_app.step_status"] == status
    assert turn["pypsa_app.fact.specs_ready"] is ready
    assert len(facts) == reads


async def test_a_failed_turn_carries_the_skeleton(probe: Probe, world: World) -> None:
    exporter = tracing()

    def boom() -> None:
        msg = "no model"
        raise RuntimeError(msg)

    probe.on_request = boom

    events = await world.run(_turn(world))

    assert of(events, Failed)
    (turn,) = _turns(exporter)
    assert turn["pypsa_app.step_id"] == "s1"
    assert turn["pypsa_app.step_status"] == "active"


async def test_a_refused_last_read_keeps_the_start_walk(
    probe: Probe, world: World, caplog: pytest.LogCaptureFixture
) -> None:
    exporter = tracing()

    def disable_user() -> None:
        with new_session() as db:
            user = db.get(User, world.user.id)
            assert user is not None
            user.status = UserStatus.DISABLED
            db.commit()

    probe.on_request = disable_user

    events = await world.run(_turn(world))

    assert of(events, Failed) == []
    (turn,) = _turns(exporter)
    assert turn["pypsa_app.step_id"] == "s1"
    assert turn["pypsa_app.step_status"] == "active"
    assert any(
        r.levelname == "WARNING" and getattr(r, "message_id", None)
        for r in caplog.records
        if r.name == "pypsa_app.backend.agent.runner"
    )


async def test_a_closed_stream_still_reads_the_last_walk(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    exporter = tracing()
    turn = _turn(world)
    reads = _counted(monkeypatch, "entered")
    signals = world.runner.run(turn, turn_deps(turn, None))

    await anext(signals)
    await signals.aclose()

    assert reads == ["s1"]
    assert len(_turns(exporter)) == 1


async def test_model_call_spans_name_the_node(world: World) -> None:
    exporter = tracing()

    await world.run(_turn(world))

    names = {
        s.attributes["gen_ai.agent.name"]
        for s in finished(exporter)
        if "gen_ai.agent.name" in s.attributes
    }
    assert names == {"a"}


async def test_off_exports_nothing_and_reads_no_walk(
    probe: Probe, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    exporter = InMemorySpanExporter()
    telemetry.configure(exporter, level="off")
    reads = _counted(monkeypatch, "entered")
    probe.plan = [("b", {"topic": "wind"})]

    events = await world.run(_turn(world))

    assert of(events, Failed) == []
    assert world.session().holder() == "s2"
    assert exporter.get_finished_spans() == ()
    assert reads == []


async def test_a_failing_walk_does_not_fail_the_handover(
    probe: Probe, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    exporter = tracing()
    turn = _turn(world)
    _break_walks(monkeypatch)
    probe.plan = [("b", {"topic": "wind"})]

    events = await world.run(turn)

    assert of(events, Failed) == []
    assert world.session().holder() == "s2"
    (span,) = _turns(exporter)
    assert span["pypsa_app.step_status"] == "active"


def test_a_side_branch_step_says_who_spawned_it_and_whether_it_blocks(
    engine_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = World(engine_db, load_graph(WATCH_FIXTURE), monkeypatch)
    branch_id = world.session().spawn("s1", "watch", {"monitor_id": "m1"})
    session = world.session()
    step_id = session.branch(branch_id).step_ids[0]

    walk = step_walk(session, world.graph, step_id)

    assert (walk.via, walk.entered_from) == ("spawn", "s1")
    assert walk.branch_id == branch_id
    assert walk.blocking is False
    assert walk.outcome is None
    assert walk.report is None
    assert walk.facts == {}


@pytest.mark.parametrize(
    "level", [pytest.param("metadata", id="on"), pytest.param("off", id="off")]
)
def test_the_turn_input_carries_the_start_walk_only_with_tracing_on(
    db: Session, level: str
) -> None:
    settings_override(mode="server", agent={"llm_api_key": "sk-test"})
    seed_agent_models(db, "test")
    message = seed_turn(db)
    telemetry.configure(InMemorySpanExporter(), level=level)

    turn = build_turn_input(db, message, [])

    if level == "off":
        assert turn.walk is None
        return
    assert turn.walk is not None
    assert turn.walk.step_id == message.step_id
    assert turn.walk.node_id == turn.node_id


class Helper:
    """The spawn fixture's `look` family, whose report hook writes and may hold."""

    def __init__(self) -> None:
        self.holds = False
        self.held = asyncio.Event()
        self.world: World

    async def on_report(
        self,
        deps: Any,
        step_id: str,
        report: Any,
        partial: bool,  # noqa: FBT001 the hook contract is positional
    ) -> None:
        del report, partial
        with new_session() as db:
            side_branch.write_transaction(
                db,
                lambda db: (
                    chat_engine(db, self.world.graph)
                    .open(str(deps.session_id))
                    .write(step_id, "seen", "yes")
                ),
            )
        if self.holds:
            self.held.set()
            await asyncio.Event().wait()

    @property
    def family(self) -> Any:
        return SimpleNamespace(
            toolset=FunctionToolset(id="look"),
            on_report=self.on_report,
            available=lambda _deps: True,
            instructions=lambda _ctx: None,
        )


@pytest.fixture
def helper() -> Helper:
    return Helper()


@pytest.fixture
def spawner(
    engine_db: Session, monkeypatch: pytest.MonkeyPatch, helper: Helper
) -> World:
    helper.world = World(
        engine_db,
        load_graph(SPAWN_FIXTURE),
        monkeypatch,
        start="chat",
        families=(helper.family,),
    )
    return helper.world


CALL = ("helper", {"topic": "wind", "note": "dig"})
ANSWER = ("final_result", {"answer": "found", "sources": ["a"]})


def _nodes(exporter: InMemorySpanExporter) -> list[ReadableSpan]:
    return [s for s in finished(exporter) if s.name == "node:helper"]


@pytest.mark.parametrize("level", ["metadata", "content"])
async def test_a_done_call_leaves_the_walk_on_its_node_span(
    probe: Probe, spawner: World, level: str
) -> None:
    exporter = tracing(level)
    probe.plan = [CALL, ANSWER]

    await spawner.run(_turn(spawner, node_id="chat"))

    (node,) = _nodes(exporter)
    walk = dict(node.attributes)
    assert walk["pypsa_app.role"] == "node:helper"
    assert walk["pypsa_app.session_id"] == str(spawner.row.id)
    assert walk["pypsa_app.node_id"] == "helper"
    assert walk["pypsa_app.step_via"] == "spawn"
    assert walk["pypsa_app.step_from"] == "s1"
    assert walk["pypsa_app.blocking"] is True
    assert walk["pypsa_app.step_status"] == "closed"
    assert walk["pypsa_app.outcome"] == "done"
    assert walk["pypsa_app.graph_hash"] == graph_hash(spawner.graph)
    assert node.status.status_code is StatusCode.UNSET
    if level == "content":
        assert walk["pypsa_app.received"] == '{"topic":"wind","depth":1}'
        assert walk["pypsa_app.received_note"] == "dig"
        assert walk["pypsa_app.report"] == '{"answer":"found","sources":["a"]}'
        assert walk["pypsa_app.values"] == '{"seen":"yes"}'
    else:
        assert not PAYLOAD_KEYS & walk.keys()
    spans = {s.context.span_id: s for s in finished(exporter)}
    assert spans[node.parent.span_id].attributes["gen_ai.tool.name"] == "helper"
    (child,) = [
        s
        for s in spans.values()
        if s.name.startswith("invoke_agent")
        and s.attributes["gen_ai.agent.name"] == "helper"
    ]
    assert child.parent.span_id == node.context.span_id


@pytest.mark.parametrize("level", ["metadata", "content"])
async def test_a_failing_node_marks_its_span_and_says_failed(
    probe: Probe, spawner: World, level: str
) -> None:
    exporter = tracing(level)
    probe.plan = [CALL]

    def fail_the_child() -> None:
        if len(probe.requests) == 2:
            msg = "boom"
            raise RuntimeError(msg)

    probe.on_request = fail_the_child

    events = await spawner.run(_turn(spawner, node_id="chat"))

    assert of(events, Failed) == []
    (node,) = _nodes(exporter)
    assert node.attributes["pypsa_app.outcome"] == "failed"
    assert node.attributes["pypsa_app.step_status"] == "closed"
    assert node.status.status_code is StatusCode.ERROR
    assert [e.name for e in node.events] == ["exception"]
    if level == "content":
        assert node.attributes["pypsa_app.report_note"] == GENERIC_FAILURE
    else:
        assert "pypsa_app.report_note" not in node.attributes


async def test_a_budget_stop_fails_the_node_span_and_the_turn(
    probe: Probe, spawner: World
) -> None:
    exporter = tracing()
    probe.plan = [CALL]
    turn = _turn(spawner, node_id="chat")
    deps = turn_deps(turn, None)
    deps.budget = TreeBudget(limit=1)

    events = [s async for s in spawner.runner.run(turn, deps)]

    (failed,) = of(events, Failed)
    assert failed.failure.kind == "budget"
    (node,) = _nodes(exporter)
    assert node.attributes["pypsa_app.outcome"] == "failed"
    assert node.status.status_code is StatusCode.ERROR
    assert [e.name for e in node.events] == ["exception"]


async def test_a_turn_cancelled_in_the_report_hook_says_cancelled(
    probe: Probe, spawner: World, helper: Helper
) -> None:
    exporter = tracing()
    probe.plan = [CALL, ANSWER]
    helper.holds = True
    turn = _turn(spawner, node_id="chat")

    task = asyncio.create_task(spawner.run(turn))
    await asyncio.wait_for(helper.held.wait(), 10)
    assert _nodes(exporter) == []
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    (node,) = _nodes(exporter)
    assert node.attributes["pypsa_app.outcome"] == "cancelled"
    assert node.attributes["pypsa_app.step_status"] == "closed"
    assert node.status.status_code is StatusCode.UNSET


async def test_cancelling_a_reported_branch_returns_its_walk(
    probe: Probe, spawner: World
) -> None:
    exporter = tracing()
    probe.plan = [CALL, ANSWER]
    await spawner.run(_turn(spawner, node_id="chat"))
    (node,) = _nodes(exporter)
    branch_id = node.attributes["pypsa_app.branch_id"]

    spawner.db.expire_all()
    walk = side_branch.write_transaction(
        spawner.db,
        lambda db: side_branch.cancel_branch(
            db, spawner.graph, spawner.row.id, branch_id
        ),
    )

    assert walk is not None
    assert walk.outcome == "done"


async def test_a_call_refused_before_a_branch_has_no_node_span(
    probe: Probe, spawner: World
) -> None:
    exporter = tracing()
    probe.plan = [("helper", {"topic": 5})]

    await spawner.run(_turn(spawner, node_id="chat"))

    assert _nodes(exporter) == []


async def test_a_failing_walk_does_not_fail_the_spawn(
    probe: Probe, spawner: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    exporter = tracing()
    turn = _turn(spawner, node_id="chat")
    _break_walks(monkeypatch)
    probe.plan = [CALL, ANSWER]

    events = await spawner.run(turn)

    assert of(events, Failed) == []
    (report,) = spawner.session().step("s1").reports
    assert report.outcome.value == "done"
    (node,) = _nodes(exporter)
    assert "pypsa_app.step_id" not in node.attributes


async def test_a_call_with_no_model_exports_the_failed_branch(
    probe: Probe, spawner: World
) -> None:
    exporter = tracing()
    probe.plan = [CALL]

    def drop_the_models() -> None:
        if len(probe.requests) == 1:
            with new_session() as db:
                db.query(AgentModel).delete()
                db.commit()

    probe.on_request = drop_the_models

    await spawner.run(_turn(spawner, node_id="chat"))

    (node,) = _nodes(exporter)
    assert node.attributes["pypsa_app.outcome"] == "failed"
    assert node.attributes["pypsa_app.step_from"] == "s1"


def test_a_stale_blocking_branch_exports_failed(db: Session) -> None:
    seed_agent_models(db, "test")
    message = seed_turn(db)
    session_id, step_id = message.session_id, message.step_id
    side_branch.write_transaction(
        db,
        lambda db: (
            chat_engine(db)
            .open(str(session_id))
            .spawn(step_id, "diagnosis", {"run_id": "r"})
        ),
    )
    exporter = tracing()

    side_branch.write_transaction(
        db, lambda db: fail_stale_branches(db, session_id, step_id)
    )

    (node,) = finished(exporter)
    assert node.name == "node:diagnosis"
    assert node.attributes["pypsa_app.outcome"] == "failed"
    assert node.attributes["pypsa_app.session_id"] == str(session_id)
    assert node.parent is None


async def test_a_handover_exports_the_watch_it_cancels(
    probe: Probe, engine_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = World(engine_db, load_graph(WATCH_FIXTURE), monkeypatch)

    def arm_two(db: Session) -> list[str]:
        session = chat_engine(db, world.graph).open(str(world.row.id))
        return [
            session.spawn("s1", "watch", {"monitor_id": name})
            for name in ("old", "new")
        ]

    old, _new = side_branch.write_transaction(engine_db, arm_two)
    exporter = tracing()
    probe.plan = [("c", {})]

    await world.run(_turn(world))

    (node,) = [s for s in finished(exporter) if s.name == "node:watch"]
    assert node.attributes["pypsa_app.branch_id"] == old
    assert node.attributes["pypsa_app.outcome"] == "cancelled"


@pytest.mark.parametrize("level", ["metadata", "content", "off"])
async def test_a_handover_a_call_and_a_watch_export_one_connected_route(
    probe: Probe, engine_db: Session, monkeypatch: pytest.MonkeyPatch, level: str
) -> None:
    world = World(engine_db, chat_graph(), monkeypatch, start="chat", families=FAMILIES)
    run = add_run(engine_db, project=world.project, exit_code=None)
    exporter = tracing(level)
    probe.plan = [
        ("diagnosis", {"run_id": str(run.id)}),
        (
            "final_result",
            {"outcome": "not_diagnosable", "run_id": str(run.id), "reason": "live"},
        ),
        ("study_scope", {"topic": "e-fuels", "note": "settled"}),
    ]

    def arm() -> None:
        if len(probe.requests) != 1:
            return
        with new_session() as db:
            arm_by_subject(
                db,
                access=editor_access(world.project, world.user),
                session=db.merge(world.row, load=False),
                subject_id=run.id,
                timeout=None,
            )
            db.commit()

    probe.on_request = arm
    # The diagnosis call is offered only on a turn with code execution.
    project = ProjectDirInfo(
        project_id=str(world.project.id), workflow_url="http://repo", workdir="."
    )
    turn = _turn(world, node_id="chat", exec=EXEC_CONFIG, project=project)
    deps = turn_deps(turn, CallSurface(RecordingExecutor(), FakeEnvs()))
    events = [s async for s in world.runner.run(turn, deps)]
    assert of(events, Failed) == []
    scope_step = world.session().holder()
    probe.plan = []

    await world.run(_turn(world, scope_step, "study_scope"))

    spans = finished(exporter)
    if level == "off":
        assert spans == []
        return
    walks = [s for s in spans if "pypsa_app.step_id" in s.attributes]
    assert sorted(s.name for s in walks) == [
        "node:diagnosis",
        "node:watch",
        "turn",
        "turn",
    ]
    by_name = {s.name: s.attributes for s in walks if s.name != "turn"}
    first, second = [s.attributes for s in walks if s.name == "turn"]
    steps = {s.attributes["pypsa_app.step_id"] for s in walks}
    assert {
        s.attributes["pypsa_app.step_from"]
        for s in walks
        if "pypsa_app.step_from" in s.attributes
    } <= steps
    assert second["pypsa_app.step_from"] == first["pypsa_app.step_id"]
    assert second["pypsa_app.step_via"] == "next"
    assert by_name["node:diagnosis"]["pypsa_app.outcome"] == "done"
    assert "pypsa_app.outcome" not in by_name["node:watch"]
    assert by_name["node:watch"]["pypsa_app.step_status"] == "waiting"
    served = loaded_definition(engine_db).hash
    assert {s.attributes["pypsa_app.graph_hash"] for s in walks} == {served}
    armed = next(s for s in walks if s.name == "node:watch")
    turn = next(s for s in spans if s.name == "turn")
    assert armed.context.trace_id == turn.context.trace_id
    payload = set().union(*(s.attributes.keys() for s in walks)) & PAYLOAD_KEYS
    assert bool(payload) is (level == "content")
