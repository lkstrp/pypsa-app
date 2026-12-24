"""The `bundle_review` node, reached from a real chat turn through `turn_events`."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import ValidationError
from pydantic_ai.messages import ModelMessage, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from sqlalchemy import select

from contextgraph import Engine, InMemoryStore, Outcome
from pypsa_app.backend.agent import bundle_review_tools, review_knowledge_tools
from pypsa_app.backend.agent.loop import turn_deps
from pypsa_app.backend.agent.primary import FAMILIES
from pypsa_app.backend.agent.runner import turn_events
from pypsa_app.backend.agent.spawn import spawn_tools
from pypsa_app.backend.graph.bundle_review import BundleReviewReport
from pypsa_app.backend.models import AgentMessage, AgentSession, Study, User
from pypsa_app.backend.schemas.agent import (
    BranchReportPart,
    CallTarget,
    GraphNode,
)
from pypsa_app.backend.schemas.study import BundleReview, ReviewFinding
from pypsa_app.backend.schemas.turn import ProjectDirInfo
from pypsa_app.backend.services.assistant.graph import chat_graph
from pypsa_app.backend.services.assistant.graph_store import (
    DbSessionStore,
    MessageThreads,
)
from pypsa_app.backend.services.assistant.turn_sink import NewPart
from pypsa_app.backend.services.study.review import bundle_hash
from pypsa_app.backend.workdir.paths import study_review_configfile
from runner.calls._runtime import CallSurface
from tests.support.agent import (
    EXEC_CONFIG,
    bare_deps,
    branch_reports,
    call_delta,
    deps_for,
    local_exec,
    make_turn,
    of,
    returned,
    run_context,
    tool_calls,
    tool_results,
)
from tests.support.agent_llm import patch_build_model, seed_agent_models
from tests.support.fakes.envs import FakeEnvs
from tests.support.fakes.executor import RecordingExecutor
from tests.support.knowledge import FIXTURE_TREE, fixture_knowledge
from tests.support.settings import settings_override
from tests.support.study import (
    GOOD_SPECS,
    bundle_doc,
    local_git_repo,
    registered_project,
    settle_all,
    study_for,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.assistant.turn_sink import TurnSignal

MODEL = "test-model"
SUMMARY = "The wind change lands where the agreement says."
REPORT = {
    "outcome": "reviewed",
    "findings": [
        {
            "severity": "advisory",
            "target": "frame",
            "problem": "horizon is a single year",
            "evidence": "config/config.default.yaml:2",
        }
    ],
    "dry_run_ok": True,
    "dry_run_tail": "all fine",
    "plain_summary": SUMMARY,
}


class Script:
    """How the scripted reviewer behaves, and what chat got back."""

    read = True  # the reviewer reads the bundle first
    dry = False  # and dry-runs it
    outcome = "reviewed"
    endless = False  # the reviewer never reports, so its requests run out
    returned: Any = None  # what the `bundle_review` tool handed chat
    read_result: Any = None  # what `read_bundle` handed the reviewer
    after_read: Any = None  # called once, between `read_bundle` and the report


SCRIPT = Script()


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    return {
        "mode": "server",
        "app": {"knowledge_dir": str(FIXTURE_TREE), "default_model": "alpha"},
    }


@pytest.fixture(autouse=True)
def _reset() -> None:
    global SCRIPT
    SCRIPT = Script()


def _report() -> dict[str, Any]:
    if SCRIPT.outcome == "not_reviewable":
        return {
            "outcome": "not_reviewable",
            "reason": "no bundle",
            "plain_summary": "There is nothing to review yet.",
        }
    return REPORT


async def _model(
    messages: list[ModelMessage], info: AgentInfo
) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
    names = {t.name for t in info.function_tools}
    if "bundle_review" in names:  # chat
        if not returned(messages, "bundle_review"):
            yield call_delta("bundle_review", {"note": "check the wind change"})
            return
        SCRIPT.returned = returned(messages, "bundle_review")[0].content
        yield "reviewed"
        return
    out = info.output_tools[0].name
    returns = sum(isinstance(p, ToolReturnPart) for m in messages for p in m.parts)
    if returned(messages, "read_bundle"):
        SCRIPT.read_result = returned(messages, "read_bundle")[0].content
        if SCRIPT.after_read is not None:
            SCRIPT.after_read()
            SCRIPT.after_read = None
    if "read_bundle" not in names:  # the salvage run, with no tools
        yield call_delta(out, _report())
    elif SCRIPT.endless:
        yield call_delta("read_bundle", {})
    elif returns == 0 and SCRIPT.read:
        yield call_delta("read_bundle", {})
    elif SCRIPT.dry and returns == SCRIPT.read:
        yield call_delta("dry_run", {})
    else:
        yield call_delta(out, _report())


class World:
    def __init__(
        self, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        settings_override(
            mode="server",
            app={
                "data_dir": str(tmp_path),
                "knowledge_dir": str(FIXTURE_TREE),
                "default_model": "alpha",
            },
            agent={"llm_api_key": "sk-test", "model_tiers": {"standard": MODEL}},
        )
        seed_agent_models(db, MODEL)
        user = db.scalar(select(User).where(User.username == "system"))
        project = registered_project(db, user, local_git_repo(tmp_path))
        row = AgentSession(user_id=user.id, project_id=project.id)
        db.add(row)
        db.flush()
        row.graph_state = (
            Engine(chat_graph(), InMemoryStore())
            .start("chat", session_id=str(row.id))
            .state.model_dump(mode="json")
        )
        message = AgentMessage(
            session_id=row.id, role="assistant", parts={}, step_id="s1"
        )
        db.add(message)
        db.commit()
        self.study = study_for(db, row)
        self.db = db
        self.project_path = project.path
        self.session_id = row.id
        self.turn = make_turn(
            session_id=row.id,
            message_id=message.id,
            user_id=user.id,
            project_id=project.id,
            prompt="review it",
            exec=EXEC_CONFIG,
            project=ProjectDirInfo(
                project_id=str(project.id), workflow_url=None, workdir=project.path
            ),
        )
        patch_build_model(monkeypatch, FunctionModel(stream_function=_model))

    def bundle(self) -> dict[str, Any]:
        settle_all(self.db, self.study)
        self.study.bundle = bundle_doc()
        self.db.commit()
        return self.study.bundle

    async def run(self) -> list[TurnSignal]:
        self.executor = RecordingExecutor()
        deps = turn_deps(self.turn, CallSurface(self.executor, FakeEnvs()))
        return [e async for e in turn_events(self.turn, deps)]

    def reports(self) -> Any:
        self.db.expire_all()
        engine = Engine(
            chat_graph(), DbSessionStore(self.db), threads=MessageThreads(self.db)
        )
        return engine.open(str(self.session_id)).step("s1").reports

    def stored(self) -> tuple[Any, Any]:
        self.db.expire_all()
        study = self.db.get(Study, self.study.id)
        return study.review, study.review_bundle_hash


@pytest.fixture
def world(engine_db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    return World(engine_db, tmp_path, monkeypatch)


async def test_a_complete_review_is_stored_with_the_hash_read_by_read_bundle(
    world: World,
) -> None:
    bundle = world.bundle()

    events = await world.run()

    review, reviewed_hash = world.stored()
    assert reviewed_hash == bundle_hash(bundle)
    assert BundleReview.model_validate(review).plain_summary == SUMMARY
    assert review["outcome"] == "reviewed"
    assert review["findings"][0]["target"] == "frame"
    outer = next(c for c in tool_calls(events) if c.name == "bundle_review")
    child = [c for c in tool_calls(events) if c.agent == "bundle_review"]
    assert {c.name for c in child} == {"read_bundle"}
    assert all(c.parent_id == outer.id for c in child)


async def test_the_review_adds_its_report_part_after_the_reviewers_calls(
    world: World,
) -> None:
    world.bundle()

    events = await world.run()

    node = GraphNode(id="bundle_review", title="Bundle review")
    outer = next(c for c in tool_calls(events) if c.name == "bundle_review")
    assert outer.target == CallTarget(edge="spawn", node=node)
    parts = [e.part for e in of(events, NewPart)]
    (part,) = branch_reports(events)
    assert part == BranchReportPart(
        type="branch-report",
        call_id=outer.id,
        node=node,
        outcome="reported",
        summary=SUMMARY,
        dry_run_ok=True,
        findings=[ReviewFinding(**REPORT["findings"][0])],
    )
    child = [p for p in tool_calls(events) if p.agent == "bundle_review"]
    assert child
    assert all(parts.index(c) < parts.index(part) for c in child)


async def test_read_bundle_hands_the_reviewer_its_material(world: World) -> None:
    world.bundle()

    await world.run()

    material = SCRIPT.read_result
    assert material["question"] == GOOD_SPECS["question"]["value"]
    assert material["bundle"] == world.study.bundle
    assert "topic_card: heat-decarbonisation" in material["cited_ids"]
    assert "generation_conversion/wind" in " ".join(material["cited_ids"])
    assert material["check_study_verdict"]


async def test_the_bundle_changing_after_the_read_keeps_the_read_hash(
    world: World,
) -> None:
    bundle = world.bundle()

    def edit() -> None:
        world.study.bundle = bundle_doc(value=9.0)
        world.db.commit()

    SCRIPT.after_read = edit
    await world.run()

    assert SCRIPT.after_read is None  # the edit ran inside the review
    _review, reviewed_hash = world.stored()
    assert reviewed_hash == bundle_hash(bundle) != bundle_hash(world.study.bundle)


async def test_a_run_cut_short_stores_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.bundle()
    SCRIPT.endless = True
    monkeypatch.setattr("pypsa_app.backend.agent.spawn.SIDE_REQUEST_LIMIT", 3)

    await world.run()

    assert SCRIPT.returned["outcome"] == "done"
    assert SCRIPT.returned["report"]["outcome"] == "reviewed"
    assert world.stored() == (None, None)


async def test_a_not_reviewable_report_stores_nothing(world: World) -> None:
    world.bundle()
    SCRIPT.outcome = "not_reviewable"

    events = await world.run()

    assert SCRIPT.returned["report"]["outcome"] == "not_reviewable"
    assert world.stored() == (None, None)
    (part,) = branch_reports(events)
    assert (part.outcome, part.summary) == ("declined", "no bundle")


async def test_a_review_without_read_bundle_fails_and_stores_nothing(
    world: World,
) -> None:
    world.bundle()
    SCRIPT.read = False

    await world.run()

    assert SCRIPT.returned["outcome"] == "failed"
    assert "read_bundle" in SCRIPT.returned["note"]
    assert world.stored() == (None, None)


async def test_with_no_bundle_read_bundle_errors_and_the_report_is_not_reviewable(
    world: World,
) -> None:
    SCRIPT.outcome = "not_reviewable"

    await world.run()

    assert "no bundle to review" in SCRIPT.read_result["error"]
    assert SCRIPT.returned["report"]["outcome"] == "not_reviewable"
    assert world.stored() == (None, None)


async def test_chats_tool_result_and_the_stored_report_match(world: World) -> None:
    world.bundle()

    events = await world.run()

    (report,) = world.reports()
    assert report.outcome is Outcome.DONE
    assert report.fields == SCRIPT.returned["report"]
    stored = BundleReviewReport.model_validate_json(json.dumps(report.fields))
    assert stored.plain_summary == SUMMARY
    (result,) = tool_results(events, "bundle_review")
    assert '"outcome": "done"' in result.summary


async def test_the_dry_run_folds_the_bundle_to_the_review_path(world: World) -> None:
    world.bundle()
    SCRIPT.dry = True

    await world.run()

    [call] = world.executor.calls
    configfile = study_review_configfile(world.session_id)
    assert call.argv[5:8] == ["snakemake", "-n", "--configfile"]
    assert call.argv[8] == configfile
    assert (Path(world.project_path) / configfile).is_file()
    assert call.job == "dryrun"


async def test_a_failing_gate_returns_its_fail_lines_and_runs_nothing(
    engine_db: Session, tmp_path: Path
) -> None:
    user = engine_db.scalar(select(User).where(User.username == "system"))
    project = registered_project(engine_db, user, local_git_repo(tmp_path))
    session = AgentSession(user_id=user.id, project_id=project.id)
    engine_db.add(session)
    engine_db.commit()
    study_for(engine_db, session)
    executor = RecordingExecutor()
    deps = deps_for(
        engine_db,
        user=user,
        project_row=project,
        session=session,
        project=ProjectDirInfo(
            project_id=str(project.id), workflow_url=None, workdir=project.path
        ),
        exec=local_exec(executor=executor, envs=FakeEnvs()),
    )

    result = await bundle_review_tools.dry_run(run_context(deps))

    assert "bundle-missing" in json.dumps(result)
    assert executor.calls == []


def test_the_toolset_holds_no_spawn_or_user_facing_tool() -> None:
    held = set(bundle_review_tools.toolset.tools) | set(
        review_knowledge_tools.toolset.tools
    )

    assert held == {
        "read_bundle",
        "read_file",
        "run_shell",
        "dry_run",
        "get_topic_approach",
        "get_carrier",
        "get_method",
    }
    assert not spawn_tools(chat_graph(), "bundle_review", FAMILIES).tools
    assert set(chat_graph().node("bundle_review").tools) == {
        "bundle_review",
        "review_knowledge",
    }


async def test_the_knowledge_tools_hide_without_knowledge() -> None:
    async def shown(knowledge: Any) -> set[str]:
        ctx = run_context(bare_deps(knowledge=knowledge))
        return set(await review_knowledge_tools.toolset.get_tools(ctx))

    assert await shown(None) == set()
    assert await shown(fixture_knowledge()) == {
        "get_topic_approach",
        "get_carrier",
        "get_method",
    }


def test_the_spawn_tool_stales_the_study_its_review_writes() -> None:
    # `on_report` stores the review, so the client must refetch the study
    # that marks the review stale in the timeline.
    tool = spawn_tools(chat_graph(), "chat", FAMILIES).tools["bundle_review"]
    assert "study" in tool.tool_def.metadata["touches"]  # type: ignore[index]


def test_an_unreviewable_report_requires_its_reason() -> None:
    with pytest.raises(ValidationError, match="reason"):
        BundleReviewReport.model_validate({"outcome": "not_reviewable"})


def test_a_reviewed_report_requires_its_summary() -> None:
    with pytest.raises(ValidationError, match="plain_summary"):
        BundleReviewReport.model_validate({"outcome": "reviewed"})
