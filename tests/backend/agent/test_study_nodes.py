"""The study's stage nodes on the real chat graph, driven through the turn seam."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    RetryPromptPart,
)
from sqlalchemy import select

from contextgraph import Interactive, StepStatus
from pypsa_app.backend.agent.runner import FAMILIES
from pypsa_app.backend.models import AgentMessage, Study, StudyRun, utcnow
from pypsa_app.backend.services.assistant.graph import (
    chat_graph,
    current_step,
    is_study_node,
)
from pypsa_app.backend.services.assistant.turn_types import ProjectDirInfo
from pypsa_app.backend.services.study.lifecycle import open_study_of
from tests.support.agent import (
    bare_deps,
    collect_events,
    local_exec,
    make_turn,
    tool_names,
)
from tests.support.knowledge import fixture_knowledge, fixture_policy
from tests.support.networks import stamp_example_record
from tests.support.study import (
    GOOD_SPECS,
    stage_of,
    study_run,
)
from tests.support.study_chat import StudyChat
from tests.support.study_env import study_settings

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Run

TABLE: dict[str, tuple[str, ...]] = {
    "chat": (
        "exec",
        "runs",
        "documents",
        "charts",
        "networks",
        "stage",
        "knowledge",
        "katalog",
        "policy",
        "backends",
        "feedback",
    ),
    "study_scope": (
        "study_specs",
        "knowledge",
        "katalog",
        "policy",
        "documents",
        "networks",
        "stage",
        "feedback",
    ),
    "study_bundle": (
        "study_specs",
        "study_bundle",
        "knowledge",
        "katalog",
        "policy",
        "documents",
        "charts",
        "networks",
        "exec",
        "backends",
        "stage",
        "feedback",
    ),
    "study_change": (
        "study_specs",
        "study_change",
        "knowledge",
        "katalog",
        "policy",
        "documents",
        "charts",
        "networks",
        "exec",
        "runs",
        "backends",
        "stage",
        "feedback",
    ),
    "study_results": (
        "study_specs",
        "study_close",
        "knowledge",
        "katalog",
        "policy",
        "documents",
        "charts",
        "networks",
        "exec",
        "runs",
        "backends",
        "stage",
        "feedback",
    ),
}


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    return {
        **study_settings(),
        "agent": {"llm_api_key": "sk-test", "model_tiers": {"standard": "test"}},
    }


class World(StudyChat):
    """A study session whose turns carry the step and node a test names."""

    def settled_run(self, study: Study, verdict: str = "pass") -> Run:
        network = "networks/solved.record"
        stamp_example_record(self.project, network, name="solved")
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


def test_boot_enters_through_chat_and_every_study_node_has_a_next() -> None:
    graph = chat_graph()

    assert set(graph.entries) == {"chat"}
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
    world.model.plan = [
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

    world.model.plan = []
    await world.run(
        step.id,
        "study_scope",
        received=step.received.fields,
        received_note=step.received.note,
    )

    text = _instructions(world.model.requests[-1])
    assert '"topic": "alpha"' in text
    assert "wants heat in DE" in text


async def test_a_topic_without_a_card_is_refused(world: World) -> None:
    world.model.plan = [("study_scope", {"topic": "no-such-topic"})]

    await world.run("s1", "chat")

    assert world.holder() == "s1"
    assert len(_retries(world.model.requests[1])) == 1


async def test_study_bundle_is_refused_while_the_specs_fail_then_taken(
    world: World,
) -> None:
    scope = world.move("s1", "study_scope")
    world.model.plan = [("study_bundle", {})]

    await world.run(scope, "study_scope")

    assert world.holder() == scope
    (retry,) = _retries(world.model.requests[1])
    assert "condition of the edge to study_bundle is false" in retry

    world.specs_ready()
    world.model.plan = [("study_bundle", {})]
    world.model.requests.clear()

    await world.run(scope, "study_scope")

    assert world.node() == "study_bundle"
    assert len(world.model.requests) == 1


async def test_study_results_is_refused_before_a_settled_run(world: World) -> None:
    scope = world.move("s1", "study_scope")
    study = world.specs_ready()
    bundle = world.move(scope, "study_bundle")
    world.model.plan = [("study_results", {"run_id": "r1"})]

    await world.run(bundle, "study_bundle")

    assert world.holder() == bundle
    (retry,) = _retries(world.model.requests[1])
    assert "condition of the edge to study_results is false" in retry

    run = world.settled_run(study)
    world.model.plan = [("study_results", {"run_id": str(run.id)})]
    world.model.requests.clear()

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
    world.model.plan = [("close_study", {"run_id": str(run.id)}), ("chat", outcome)]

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
    world.model.plan = [("chat", {"summary": "back later"})]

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
async def test_a_node_offers_only_its_tables_tools(node_id: str) -> None:
    deps = bare_deps(
        project=ProjectDirInfo(project_id="p", workdir="", model_id="alpha"),
        exec=local_exec(),
        knowledge=fixture_knowledge(),
        policy=fixture_policy(),
        local_mode=True,
        feedback_enabled=True,
        view_line="The user's stage is empty.",
        node_id=node_id,
    )

    offered = await tool_names(deps, node_id)

    graph = chat_graph()
    held = {
        name
        for family in FAMILIES
        if family.toolset.id in TABLE[node_id]
        for name in family.toolset.tools
    }
    spawned = {
        edge.target for edge in graph.spawn_edges(node_id) if edge.target != "watch"
    }
    taken = {edge.target for edge in graph.next_edges(node_id)}
    assert offered == held | spawned | taken | {"ask"}
    study_tools = {
        "settle_spec": {
            "study_scope",
            "study_bundle",
            "study_change",
            "study_results",
        },
        "write_bundle": {"study_bundle"},
        "submit_bundle": {"study_bundle"},
        "close_study": {"study_results"},
    }
    assert {t: t in offered for t in study_tools} == {
        t: node_id in nodes for t, nodes in study_tools.items()
    }


def test_reloading_the_session_returns_the_stage_the_user_left(world: World) -> None:
    world.specs_ready()
    step = world.move("s1", "study_scope")
    step = world.move(step, "study_bundle")

    assert current_step(world.db, world.row.id) == step
    assert world.node() == "study_bundle"
