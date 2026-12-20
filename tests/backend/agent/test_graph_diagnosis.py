"""The `diagnosis` node, reached from a real chat turn through `turn_events`."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import ValidationError
from pydantic_ai.messages import ModelMessage, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from sqlalchemy import select

from contextgraph import Engine, InMemoryStore, Outcome
from pypsa_app.backend.agent.loop import turn_deps
from pypsa_app.backend.agent.runner import turn_events
from pypsa_app.backend.graph.diagnosis import DiagnosisReport
from pypsa_app.backend.models import AgentMessage, AgentSession, MessageStatus, Project
from pypsa_app.backend.schemas.boards import Board
from pypsa_app.backend.schemas.run import RunJobFailure
from pypsa_app.backend.schemas.turn import ProjectDirInfo
from pypsa_app.backend.services import boards
from pypsa_app.backend.services.assistant import turn_actions
from pypsa_app.backend.services.assistant.graph import chat_graph
from pypsa_app.backend.services.assistant.graph_store import (
    DbSessionStore,
    MessageThreads,
)
from pypsa_app.backend.services.assistant.results import (
    AgentLiveRunResponse,
    AgentRunStatusResponse,
)
from pypsa_app.backend.services.assistant.session_log import MemorySessionLog
from pypsa_app.backend.services.assistant.session_view import message_responses
from pypsa_app.backend.services.assistant.turn_sink import TurnSink
from runner.calls._runtime import CallSurface
from tests.support.agent import (
    EXEC_CONFIG,
    bare_deps,
    call_delta,
    handover_line,
    local_exec,
    make_turn,
    returned,
    tool_calls,
    tool_names,
    tool_results,
)
from tests.support.agent_llm import patch_build_model, seed_agent_models
from tests.support.agent_monitors import add_session
from tests.support.agent_services import stub_service
from tests.support.fakes.envs import FakeEnvs
from tests.support.fakes.executor import RecordingExecutor
from tests.support.settings import settings_override
from tests.support.users import add_project, add_user
from tests.support.workdir import materialize

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.assistant.turn_input import TurnInput
    from pypsa_app.backend.services.assistant.turn_sink import TurnSignal

MODEL = "test-model"
RUN_ID = "8a3a2e6e-0000-0000-0000-000000000000"
CAUSE = "the solver time limit is too low"
FAILED_RUN = AgentRunStatusResponse(
    run_id=uuid.UUID(RUN_ID),
    status="FAILED",
    cancelling=False,
    configfile="config/run.yaml",
    error="rule solve failed",
    failed_jobs=[
        RunJobFailure(
            snakemake_job_id=1,
            rule="solve",
            error_message="TimeLimit",
            traceback="tb",
        )
    ],
    dispatched_by_session=True,
)
LIVE_RUN = AgentRunStatusResponse(
    run_id=uuid.UUID(RUN_ID),
    status="RUNNING",
    cancelling=False,
    dispatched_by_session=True,
)
IDLE = AgentLiveRunResponse(run_id=None, status=None, name=None, cancellable=False)
EMPTY_BOARD = Board(
    scope_kind="run",
    scope_id=RUN_ID,
    name="run",
    version="",
    figures=[],
    hidden=[],
    skipped=[],
)
REPORT = {
    "outcome": "diagnosed",
    "run_id": RUN_ID,
    "cause": CAUSE,
    "cause_class": "resource-kill",
    "evidence": "TimeLimit in the solve traceback",
    "fix": {
        "file": "c.yaml",
        "key": "t",
        "old_value": "",
        "new_value": "1",
        "why": "w",
    },
    "dry_run_ok": True,
    "dry_run_tail": "all fine",
    "plain_summary": "The solver ran out of time.",
}


class Script:
    """How the scripted diagnosis agent behaves, and what chat got back."""

    live = False  # the agent finds a live run
    job = False  # the agent also reads the failed job's lines
    cause_class = "resource-kill"
    returned: Any = None  # what the `diagnosis` tool handed chat
    hold = False  # the agent stalls after its first tool result
    entered: asyncio.Event | None = None


SCRIPT = Script()


@pytest.fixture(autouse=True)
def _reset() -> None:
    global SCRIPT
    SCRIPT = Script()


async def _model(
    messages: list[ModelMessage], info: AgentInfo
) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
    names = {t.name for t in info.function_tools}
    if "diagnosis" in names:  # chat
        if not returned(messages, "diagnosis"):
            yield call_delta(
                "diagnosis", {"run_id": RUN_ID, "note": "it failed in solve"}
            )
            return
        SCRIPT.returned = returned(messages, "diagnosis")[0].content
        yield "diagnosed"
        return
    out = info.output_tools[0].name
    returns = sum(isinstance(p, ToolReturnPart) for m in messages for p in m.parts)
    status = {"run_id": RUN_ID}
    if SCRIPT.hold and returns == 1:
        assert SCRIPT.entered is not None
        SCRIPT.entered.set()
        await asyncio.Event().wait()
    if returns == 0:
        yield call_delta("get_run_status", status)
    elif SCRIPT.job and returns == 1:
        yield call_delta("get_run_status", {**status, "job": 1})
    elif SCRIPT.live:
        live = {
            "outcome": "not_diagnosable",
            "run_id": RUN_ID,
            "status": "RUNNING",
            "reason": "the run has not finished",
        }
        yield call_delta(out, live)
    elif returns == 1 + SCRIPT.job:
        edit = {
            "path": "config/config.yaml",
            "old_string": "time_limit: 10",
            "new_string": "time_limit: 100",
        }
        yield call_delta("edit_file", edit)
    elif returns == 2 + SCRIPT.job:
        yield call_delta("dry_run", {"configfile": "config/run.yaml"})
    else:
        yield call_delta(out, {**REPORT, "cause_class": SCRIPT.cause_class})


class World:
    def __init__(
        self, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        settings_override(
            mode="server",
            app={"data_dir": str(tmp_path)},
            agent={"llm_api_key": "sk-test", "model_tiers": {"standard": MODEL}},
        )
        seed_agent_models(db, MODEL)
        user = add_user(db)
        project = add_project(db, user)
        project.workflow_sha = "a" * 40
        db.commit()
        self.workdir = materialize(db.get(Project, project.id))
        (self.workdir / "config").mkdir(parents=True, exist_ok=True)
        (self.workdir / "config" / "config.yaml").write_text("time_limit: 10\n")
        row = add_session(db, user, project)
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
        self.db = db
        self.session_id = row.id
        self.turn: TurnInput = make_turn(
            session_id=row.id,
            message_id=message.id,
            user_id=user.id,
            project_id=project.id,
            prompt="why did my run fail",
            exec=EXEC_CONFIG,
            project=ProjectDirInfo(
                project_id=str(project.id),
                workflow_url="http://repo",
                workdir=str(self.workdir),
            ),
        )
        self.serve(monkeypatch, FAILED_RUN)
        patch_build_model(monkeypatch, FunctionModel(stream_function=_model))

    def serve(
        self, monkeypatch: pytest.MonkeyPatch, view: AgentRunStatusResponse
    ) -> Any:
        stub_service(monkeypatch, turn_actions, "session_live_run", returns=IDLE)
        stub_service(monkeypatch, boards, "board", returns=EMPTY_BOARD)
        stub_service(
            monkeypatch,
            boards,
            "compare_view",
            returns=boards.CompareView([], EMPTY_BOARD),
        )
        return stub_service(monkeypatch, turn_actions, "session_run_view", returns=view)

    async def run(self, executor: RecordingExecutor | None = None) -> list[TurnSignal]:
        self.executor = executor or RecordingExecutor()
        deps = turn_deps(self.turn, CallSurface(self.executor, FakeEnvs()))
        return [e async for e in turn_events(self.turn, deps)]

    def reports(self) -> Any:
        self.db.expire_all()
        engine = Engine(
            chat_graph(), DbSessionStore(self.db), threads=MessageThreads(self.db)
        )
        return engine.open(str(self.session_id)).step("s1").reports


@pytest.fixture
def world(engine_db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    return World(engine_db, tmp_path, monkeypatch)


async def test_chats_tool_result_carries_the_diagnosis(world: World) -> None:
    events = await world.run()

    assert SCRIPT.returned["outcome"] == "done"
    assert SCRIPT.returned["report"]["cause"] == CAUSE
    assert SCRIPT.returned["report"]["cause_class"] == "resource-kill"
    assert SCRIPT.returned["report"]["dry_run_ok"] is True
    (result,) = tool_results(events, "diagnosis")
    assert CAUSE in result.summary
    outer = next(c for c in tool_calls(events) if c.name == "diagnosis")
    child = [c for c in tool_calls(events) if c.agent == "diagnosis"]
    assert {c.name for c in child} == {"get_run_status", "edit_file", "dry_run"}
    assert all(c.parent_id == outer.id for c in child)


async def test_get_run_status_sees_the_failed_job_log(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    SCRIPT.job = True
    view = world.serve(
        monkeypatch, FAILED_RUN.model_copy(update={"job_log": "solve: TimeLimit hit"})
    )

    events = await world.run()

    assert [kw["job"] for _, kw in view.calls] == [None, 1]
    assert len(tool_results(events, "get_run_status")) == 2
    assert SCRIPT.returned["outcome"] == "done"


async def test_edit_file_writes_through_the_workdir_service(world: World) -> None:
    await world.run()

    assert (world.workdir / "config" / "config.yaml").read_text() == "time_limit: 100\n"


async def test_dry_run_is_a_dryrun_job_of_snakemake_n(world: World) -> None:
    await world.run()

    [call] = world.executor.calls
    assert call.argv[:5] == [
        "pixi",
        "run",
        "--manifest-path",
        "/store/envs/abc/pixi.toml",
        "--no-install",
    ]
    assert call.argv[5:8] == ["snakemake", "-n", "--configfile"]
    assert call.argv[8:] == ["config/run.yaml"]
    assert call.job == "dryrun"


async def test_a_live_run_is_not_diagnosable(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    SCRIPT.live = True
    world.serve(monkeypatch, LIVE_RUN)

    await world.run()

    assert SCRIPT.returned["outcome"] == "done"
    assert SCRIPT.returned["report"]["outcome"] == "not_diagnosable"
    assert SCRIPT.returned["report"]["status"] == "RUNNING"
    assert world.executor.calls == []


async def test_a_bad_cause_class_is_a_failed_report(world: World) -> None:
    SCRIPT.cause_class = "cosmic-rays"

    await world.run()

    assert SCRIPT.returned["outcome"] == "failed"
    assert SCRIPT.returned["report"] is None


async def test_the_child_call_is_nested_stored_and_hidden_from_the_view(
    world: World,
) -> None:
    world.db.get(AgentMessage, world.turn.message_id).status = MessageStatus.STREAMING
    world.db.commit()
    sink = TurnSink(
        MemorySessionLog(),
        world.session_id,
        world.turn.message_id,
        parts=(),
        handover_line=handover_line,
    )
    events = await world.run()
    for event in events:
        sink.put(event)
    assert await sink.finish("complete") is True

    outer = next(c for c in tool_calls(events) if c.name == "diagnosis")
    (child,) = [c for c in tool_calls(events) if c.name == "get_run_status"]
    assert child.agent == "diagnosis"
    assert child.parent_id == outer.id
    (report,) = world.reports()
    assert report.outcome is Outcome.DONE
    assert report.fields["outcome"] == "diagnosed"

    world.db.expire_all()
    session = world.db.get(AgentSession, world.session_id)
    shown = message_responses(world.db, session)
    assert [m.id for m in shown] == [world.turn.message_id]
    calls = {
        p.id: p for p in shown[0].parts.parts if getattr(p, "type", "") == "tool-call"
    }
    assert calls[child.id].parent_id == outer.id
    assert calls[child.id].agent == "diagnosis"
    side = world.db.scalars(
        select(AgentMessage).where(AgentMessage.step_id == report.step_id)
    ).all()
    assert len(side) == 1


async def test_cancelling_the_turn_mid_diagnosis_leaves_a_cancelled_report(
    world: World,
) -> None:
    SCRIPT.hold = True
    SCRIPT.entered = asyncio.Event()

    async def drive() -> None:
        await world.run()

    task = asyncio.create_task(drive())
    await asyncio.wait_for(SCRIPT.entered.wait(), 10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    (report,) = world.reports()
    assert report.outcome is Outcome.CANCELLED


async def test_the_stored_report_matches_the_tool_result(world: World) -> None:
    await world.run()

    (report,) = world.reports()
    assert report.outcome is Outcome.DONE
    assert report.fields == SCRIPT.returned["report"]
    stored = DiagnosisReport.model_validate_json(json.dumps(report.fields))
    assert stored.fix is not None


@pytest.mark.parametrize("exec_on", [True, False])
async def test_the_tool_needs_exec(*, exec_on: bool, tmp_path: Path) -> None:
    deps = bare_deps(
        exec=local_exec(executor=RecordingExecutor()) if exec_on else None,
        project=ProjectDirInfo(project_id="p1", workdir=str(tmp_path)),
    )

    assert ("diagnosis" in await tool_names(deps)) is exec_on


def test_the_report_rejects_a_cause_class_outside_the_taxonomy() -> None:
    def report(**extra: str) -> DiagnosisReport:
        return DiagnosisReport.model_validate_json(
            json.dumps(
                {
                    "outcome": "diagnosed",
                    "run_id": RUN_ID,
                    "cause": CAUSE,
                    "plain_summary": "s",
                    **extra,
                }
            )
        )

    assert report().cause_class is None
    assert report(cause_class="solver").cause_class == "solver"
    with pytest.raises(ValidationError):
        report(cause_class="cosmic-rays")


@pytest.mark.parametrize(
    ("fields", "missing"),
    [
        ({"outcome": "diagnosed", "plain_summary": "s"}, "cause"),
        ({"outcome": "diagnosed", "cause": "c"}, "plain_summary"),
        ({"outcome": "not_diagnosable"}, "reason"),
    ],
)
def test_the_report_requires_what_its_outcome_fills(
    fields: dict[str, str], missing: str
) -> None:
    with pytest.raises(ValidationError, match=missing):
        DiagnosisReport.model_validate({"run_id": RUN_ID, **fields})
