"""The study's stage nodes on the real chat graph, driven through the turn seam."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    RetryPromptPart,
    TextPart,
    ToolCallPart,
)
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from sqlalchemy import select

from contextgraph import Interactive, StepStatus
from pypsa_app.backend.agent.runner import FAMILIES
from pypsa_app.backend.models import AgentMessage, Study, StudyRun, utcnow
from pypsa_app.backend.schemas.turn import ProjectDirInfo
from pypsa_app.backend.services.assistant.graph import (
    chat_engine,
    chat_graph,
    current_step,
    is_study_node,
)
from pypsa_app.backend.services.study.lifecycle import open_study_of
from tests.support.agent import collect_events, make_turn
from tests.support.agent_llm import patch_build_model, seed_agent_models
from tests.support.networks import add_network
from tests.support.study import (
    GOOD_SPECS,
    local_git_repo,
    registered_project,
    settle_all,
    stage_of,
    study_for,
    study_run,
)
from tests.support.study_env import study_settings
from tests.support.users import admin_user

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession, Project, Run

TABLE: dict[str, tuple[str, ...]] = {
    "chat": (
        "exec",
        "runs",
        "clone",
        "reports",
        "charts",
        "networks",
        "stage",
        "knowledge",
        "policy",
        "backends",
        "feedback",
    ),
    "study_scope": (
        "study_specs",
        "knowledge",
        "policy",
        "reports",
        "networks",
        "stage",
        "feedback",
    ),
    "study_bundle": (
        "study_specs",
        "study_bundle",
        "knowledge",
        "policy",
        "reports",
        "charts",
        "networks",
        "exec",
        "backends",
        "stage",
        "feedback",
    ),
    "study_results": (
        "study_specs",
        "study_bundle",
        "study_close",
        "knowledge",
        "policy",
        "reports",
        "charts",
        "networks",
        "exec",
        "runs",
        "clone",
        "backends",
        "stage",
        "feedback",
    ),
}


class Probe:
    """What the scripted model does, and what its requests offered."""

    def __init__(self) -> None:
        self.plan: list[tuple[str, dict[str, Any]]] = []
        self.requests: list[list[ModelMessage]] = []
        self.tools: list[set[str]] = []


PROBE = Probe()


@pytest.fixture(autouse=True)
def probe() -> Probe:
    global PROBE
    PROBE = Probe()
    return PROBE


def _script(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    PROBE.requests.append(list(messages))
    PROBE.tools.append({t.name for t in info.function_tools})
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


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    return {
        **study_settings(),
        "agent": {"llm_api_key": "sk-test", "model_tiers": {"standard": "test"}},
    }


class World:
    """A session on the real chat graph, started at `chat`, over a project."""

    def __init__(
        self, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from pypsa_app.backend.models import AgentSession

        seed_agent_models(db, "test")
        patch_build_model(monkeypatch, _model)
        self.db = db
        self.user = admin_user(db)
        self.project: Project = registered_project(
            db, self.user, local_git_repo(tmp_path)
        )
        self.row: AgentSession = AgentSession(
            user_id=self.user.id, project_id=self.project.id
        )
        db.add(self.row)
        # The test flush hook starts the document at `chat`, as creation does.
        db.commit()
        assert self.holder() == "s1"

    def engine_session(self) -> Any:
        self.db.expire_all()
        return chat_engine(self.db).open(str(self.row.id))

    def holder(self) -> str:
        return self.engine_session().holder()

    def node(self) -> str:
        session = self.engine_session()
        return session.step(session.holder()).node_id

    def move(self, step_id: str, target: str, fields: dict[str, Any] | None = None):
        """Take an edge through the engine, as a turn's tool would, and commit."""
        self.engine_session().take_next(step_id, target, fields or {}, None)
        self.db.commit()
        return self.holder()

    def specs_ready(self) -> Study:
        study = open_study_of(self.db, self.row.id) or study_for(self.db, self.row)
        settle_all(self.db, study, GOOD_SPECS)
        assert stage_of(self.db, self.row) == "pre-bundle"
        return study

    def settled_run(self, study: Study, verdict: str = "pass") -> Run:
        network = add_network(self.project)
        run = study_run(self.db, study=study, verify=[("solved", network)])
        row = self.db.get(StudyRun, run.id)
        row.verdict = verdict
        row.settled_at = utcnow()
        self.db.commit()
        return run

    def turn(self, step_id: str, node_id: str, **fields: Any) -> Any:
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
            project=ProjectDirInfo(
                project_id=str(self.project.id),
                workflow_url=None,
                workdir=self.project.path,
            ),
            step_id=step_id,
            node_id=node_id,
            **fields,
        )

    async def run(self, step_id: str, node_id: str, **fields: Any) -> list[Any]:
        return await collect_events(self.turn(step_id, node_id, **fields))


@pytest.fixture
def world(engine_db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    return World(engine_db, tmp_path, monkeypatch)


def _retries(messages: list[ModelMessage]) -> list[str]:
    return [
        str(p.content)
        for m in messages
        if isinstance(m, ModelRequest)
        for p in m.parts
        if isinstance(p, RetryPromptPart)
    ]


def _instructions(request: list[ModelMessage]) -> str:
    first = request[0]
    assert isinstance(first, ModelRequest)
    assert first.instructions is not None
    return first.instructions


def test_boot_has_two_entries_and_every_study_node_is_interactive_with_a_next() -> None:
    graph = chat_graph()

    assert set(graph.entries) == {"chat", "study_scope"}
    for node_id in ("study_scope", "study_bundle", "study_results"):
        node = graph.node(node_id)
        assert isinstance(node, Interactive)
        assert graph.next_edges(node_id)
        assert is_study_node(node_id)
    assert not is_study_node("chat")
    assert not is_study_node("diagnosis")


@pytest.mark.parametrize("node_id", list(TABLE))
def test_a_node_holds_exactly_the_tools_of_its_table(node_id: str) -> None:
    assert chat_graph().node(node_id).tools == TABLE[node_id]


async def test_chat_takes_study_scope_and_the_handover_reaches_the_new_step(
    world: World,
) -> None:
    PROBE.plan = [
        ("study_scope", {"topic": "alpha", "settled": "wants heat in DE", "note": "go"})
    ]

    await world.run("s1", "chat")

    session = world.engine_session()
    step = session.step(session.holder())
    assert step.node_id == "study_scope"
    assert step.status is StepStatus.ACTIVE
    assert step.received.fields == {
        "topic": "alpha",
        "settled": "wants heat in DE",
        "watches": [],
    }

    PROBE.plan = []
    await world.run(
        step.id,
        "study_scope",
        received=step.received.fields,
        received_note=step.received.note,
    )

    text = _instructions(PROBE.requests[-1])
    assert '"topic": "alpha"' in text
    assert "wants heat in DE" in text


async def test_a_topic_outside_the_tiles_is_refused(world: World) -> None:
    PROBE.plan = [("study_scope", {"topic": "no-such-topic"})]

    await world.run("s1", "chat")

    assert world.holder() == "s1"
    assert len(_retries(PROBE.requests[1])) == 1


async def test_study_bundle_is_refused_while_the_specs_fail_then_taken(
    world: World,
) -> None:
    scope = world.move("s1", "study_scope")
    PROBE.plan = [("study_bundle", {})]

    await world.run(scope, "study_scope")

    assert world.holder() == scope
    (retry,) = _retries(PROBE.requests[1])
    assert "condition of the edge to study_bundle is false" in retry

    world.specs_ready()
    PROBE.plan = [("study_bundle", {})]
    PROBE.requests.clear()

    await world.run(scope, "study_scope")

    assert world.node() == "study_bundle"
    assert len(PROBE.requests) == 1


async def test_study_results_is_refused_before_a_settled_run(world: World) -> None:
    scope = world.move("s1", "study_scope")
    study = world.specs_ready()
    bundle = world.move(scope, "study_bundle")
    PROBE.plan = [("study_results", {"run_id": "r1"})]

    await world.run(bundle, "study_bundle")

    assert world.holder() == bundle
    (retry,) = _retries(PROBE.requests[1])
    assert "condition of the edge to study_results is false" in retry

    run = world.settled_run(study)
    PROBE.plan = [("study_results", {"run_id": str(run.id)})]
    PROBE.requests.clear()

    await world.run(bundle, "study_bundle")

    session = world.engine_session()
    step = session.step(session.holder())
    assert step.node_id == "study_results"
    assert step.received.fields == {"run_id": str(run.id), "watches": []}


async def test_walking_to_study_results_and_closing_hands_the_outcome_to_chat(
    world: World,
) -> None:
    scope = world.move("s1", "study_scope")
    study = world.specs_ready()
    bundle = world.move(scope, "study_bundle")
    run = world.settled_run(study)
    results = world.move(bundle, "study_results", {"run_id": str(run.id)})
    outcome = {
        "study_id": str(study.id),
        "result_run_id": str(run.id),
        "verdict": "pass",
        "summary": "closed",
    }
    PROBE.plan = [("close_study", {"run_id": str(run.id)}), ("chat", outcome)]

    await world.run(results, "study_results", received={"run_id": str(run.id)})

    world.db.expire_all()
    closed = world.db.scalar(select(Study).where(Study.id == study.id))
    assert closed.closed_at is not None
    assert closed.result_run_id == run.id
    session = world.engine_session()
    step = session.step(session.holder())
    assert step.node_id == "chat"
    assert step.received.fields == {**outcome, "watches": []}


async def test_leaving_keeps_the_study_open_and_scope_resumes_its_specs(
    world: World,
) -> None:
    scope = world.move("s1", "study_scope")
    study = world.specs_ready()
    PROBE.plan = [("chat", {"summary": "back later"})]

    await world.run(scope, "study_scope")

    assert world.node() == "chat"
    session = world.engine_session()
    received = session.step(session.holder()).received.fields
    assert received == {
        "study_id": None,
        "result_run_id": None,
        "verdict": None,
        "summary": "back later",
        "watches": [],
    }
    world.db.expire_all()
    assert open_study_of(world.db, world.row.id).id == study.id

    again = world.move(world.holder(), "study_scope")
    assert world.holder() == again
    resumed = open_study_of(world.db, world.row.id)
    assert resumed.id == study.id
    assert set(resumed.specs) == set(GOOD_SPECS)
    assert stage_of(world.db, world.row) == "pre-bundle"


@pytest.mark.parametrize("node_id", list(TABLE))
async def test_each_node_offers_only_its_tables_tools_on_every_request(
    world: World, node_id: str
) -> None:
    study = world.specs_ready()
    run = world.settled_run(study)
    step = "s1"
    if node_id != "chat":
        step = world.move(step, "study_scope")
        if node_id != "study_scope":
            step = world.move(step, "study_bundle")
        if node_id == "study_results":
            step = world.move(step, "study_results", {"run_id": str(run.id)})
    PROBE.plan = [("no_such_tool", {})]

    await world.run(step, node_id)

    assert len(PROBE.tools) == 2
    assert all(tools == PROBE.tools[0] for tools in PROBE.tools)
    graph = chat_graph()
    allowed = {
        name
        for family in FAMILIES
        if family.toolset.id in TABLE[node_id]
        for name in family.toolset.tools
    }
    allowed |= {edge.target for edge in graph.next_edges(node_id)}
    allowed |= {spawn.target for spawn in graph.node(node_id).spawn}
    offered = PROBE.tools[0]
    assert offered <= allowed
    study_tools = {
        "settle_spec": {"study_scope", "study_bundle", "study_results"},
        "write_bundle": {"study_bundle", "study_results"},
        "submit_bundle": {"study_bundle", "study_results"},
        "close_study": {"study_results"},
    }
    for tool, nodes in study_tools.items():
        assert (tool in offered) == (node_id in nodes), tool


async def test_an_empty_start_lands_on_chat_whose_first_request_offers_no_study_tool(
    world: World,
) -> None:
    assert world.node() == "chat"

    await world.run("s1", "chat")

    assert not PROBE.tools[0] & {
        "settle_spec",
        "write_bundle",
        "submit_bundle",
        "close_study",
    }


def test_reloading_the_session_returns_the_stage_the_user_left(world: World) -> None:
    world.specs_ready()
    step = world.move("s1", "study_scope")
    step = world.move(step, "study_bundle")

    assert current_step(world.db, world.row.id) == step
    assert world.node() == "study_bundle"
