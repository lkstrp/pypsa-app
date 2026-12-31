"""`stream_nodes` tags child events and the turn stream owns its run's tasks."""

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic_ai import Agent, AgentRun, RunContext
from pydantic_ai.exceptions import UnexpectedModelBehavior
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from pydantic_ai.toolsets import FunctionToolset
from sqlalchemy.orm import Session

from pypsa_app.backend.agent import effects, exec_tools
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.effects import Effects
from pypsa_app.backend.agent.events import (
    Tag,
    TreeBudget,
    TreeBudgetExceeded,
    stream_nodes,
)
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import AgentSession, MessageStatus, Project, User
from pypsa_app.backend.schemas.agent import ChangeCardPart, ToolCallPart
from pypsa_app.backend.services.assistant.turn_sink import (
    ChangesRecorded,
    NewPart,
    TextDelta,
    ToolResult,
    TurnSignal,
)
from pypsa_app.backend.services.assistant.turn_types import ProjectDirInfo
from pypsa_app.backend.services.metering.wallets import grant
from pypsa_app.backend.services.projects.history import commit_pending
from pypsa_app.backend.services.projects.workdir import upload_workdir_file
from pypsa_app.backend.workdir import history
from pypsa_app.backend.workdir.git import restore_paths
from pypsa_app.backend.workdir.paths import project_dir
from tests.support.agent import bare_deps, deps_for
from tests.support.agent_llm import patch_build_model
from tests.support.agent_monitors import add_run
from tests.support.git import clone_seeded
from tests.support.settings import settings_override
from tests.support.turns import add_prompt, add_reply
from tests.support.users import add_project, add_user, admin_user, editor_access


def _model(tool: str = "write_file") -> FunctionModel:
    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        if len(messages) == 1:
            yield "thinking"
            yield {0: DeltaToolCall(name=tool, json_args='{"x": 1}', tool_call_id="c1")}
        else:
            yield "done"

    return FunctionModel(stream_function=stream)


def _agent() -> Agent[TurnDeps, str]:
    toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="t")

    @effects.tool(toolset, touches=frozenset({"workdir"}))
    def write_file(x: int) -> str:
        return "pong"

    child: Agent[TurnDeps, str] = Agent(
        _model(), toolsets=[toolset], deps_type=TurnDeps
    )

    return child


def _stream(
    run: AgentRun[TurnDeps, str], *, limit: int = 10, tag: Tag | None = None
) -> AsyncIterator[TurnSignal]:
    return stream_nodes(run, budget=TreeBudget(limit), user_id=uuid4(), tag=tag)


async def _events(tag: Tag | None) -> list[TurnSignal]:
    async with _agent().iter("hi", deps=bare_deps()) as run:
        return [e async for e in _stream(run, tag=tag)]


async def test_untagged_stream_carries_text_and_tool_events() -> None:
    events = await _events(None)
    assert any(isinstance(e, TextDelta) for e in events)
    calls = [e.part for e in events if isinstance(e, NewPart)]
    assert len(calls) == 1
    assert isinstance(calls[0], ToolCallPart)
    assert (calls[0].id, calls[0].name, calls[0].args) == ("c1", "write_file", {"x": 1})
    assert (calls[0].agent, calls[0].parent_id) == (None, None)
    results = [e for e in events if isinstance(e, ToolResult)]
    assert len(results) == 1
    assert results[0].touched == ["workdir"]
    assert events.index(NewPart(calls[0])) < events.index(results[0])


async def test_an_unknown_tool_yields_a_result_with_no_effects() -> None:
    agent: Agent[TurnDeps, str] = Agent(_model("nope"), deps_type=TurnDeps)

    async with agent.iter("hi", deps=bare_deps()) as run:
        events = [e async for e in _stream(run)]

    results = [e for e in events if isinstance(e, ToolResult)]
    assert len(results) == 1
    assert results[0].touched == []


async def test_tagged_stream_drops_text_and_tags_tool_call_parts() -> None:
    events = await _events(Tag(agent="s1", parent_id="p1"))
    assert not any(isinstance(e, TextDelta) for e in events)
    calls = [e.part for e in events if isinstance(e, NewPart)]
    assert len(calls) == 1
    assert isinstance(calls[0], ToolCallPart)
    assert (calls[0].agent, calls[0].parent_id) == ("s1", "p1")
    assert sum(isinstance(e, ToolResult) for e in events) == 1


async def test_budget_spends_per_model_request() -> None:
    async with _agent().iter("hi", deps=bare_deps()) as run:
        with pytest.raises(TreeBudgetExceeded, match="Request budget of 1"):
            async for _ in _stream(run, limit=1):
                pass


async def test_concurrent_spends_stop_at_the_limit(engine_db: Session) -> None:
    settings_override(mode="server", billing={"enabled": True})
    user = add_user(engine_db)
    grant(engine_db, user.id, 1, actor_id=user.id, note="x")
    user_id = user.id
    engine_db.commit()
    budget = TreeBudget(limit=2)

    results = await asyncio.gather(
        *(budget.spend(user_id) for _ in range(5)), return_exceptions=True
    )

    assert results.count(None) == 2
    assert sum(isinstance(r, TreeBudgetExceeded) for r in results) == 3


async def test_closing_the_event_stream_cancels_a_running_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pypsa_app.backend.agent.runner import runner_for, turn_events
    from pypsa_app.backend.services.assistant.turn_types import ModelConfig
    from tests.support.agent import make_turn

    started = asyncio.Event()
    cancelled: list[bool] = []
    blocker = asyncio.Event()

    toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="t")

    @effects.tool(toolset, touches=frozenset({"workdir"}))
    async def write_file(x: int) -> str:
        started.set()
        try:
            await blocker.wait()
        except asyncio.CancelledError:
            cancelled.append(True)
            raise
        return "pong"

    child: Agent[TurnDeps, str] = Agent(
        _model(), toolsets=[toolset], deps_type=TurnDeps
    )
    monkeypatch.setitem(runner_for("chat").agents, "chat", child)
    patch_build_model(monkeypatch, _model())
    request = make_turn(model=ModelConfig(model="x", api_key="k", base_url="http://x/"))
    stream = turn_events(request, bare_deps())
    async for event in stream:
        if isinstance(event, NewPart):
            break
    await asyncio.wait_for(started.wait(), 5)
    await stream.aclose()
    assert cancelled == [True]


def test_ref_part_for_reports_and_refusals() -> None:
    from uuid import uuid4

    from pypsa_app.backend.agent.events import ref_parts
    from pypsa_app.backend.schemas.agent import DocumentRefPart

    document_id = uuid4()
    chip = Effects((), DocumentRefPart)
    result = {
        "document_id": str(document_id),
        "kind": "report",
        "name": "R",
        "version": 3,
        "x": 1,
    }
    ref = ref_parts(chip, result)
    assert ref == [
        NewPart(
            DocumentRefPart(
                type="document-ref",
                document_id=document_id,
                kind="report",
                name="R",
                version=3,
            )
        )
    ]
    assert ref_parts(chip, {"error": "conflict", "status": 409}) == []
    assert ref_parts(chip, {"error": "invalid", "status": 422}) == []
    assert ref_parts(None, result) == []
    assert ref_parts(chip, {**result, "unchanged": True}) == []


async def test_a_study_tool_is_recorded_by_name_after_its_result(
    engine_db: Session,
) -> None:
    toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="t")

    @effects.tool(toolset, touches=frozenset({"study"}))
    def study_specs(ctx: RunContext[TurnDeps], x: int) -> str:
        return "pong"

    agent: Agent[TurnDeps, str] = Agent(
        _model("study_specs"), toolsets=[toolset], deps_type=TurnDeps
    )

    async with agent.iter("hi", deps=bare_deps()) as run:
        events = [e async for e in _stream(run)]

    kinds = [type(e) for e in events if isinstance(e, ToolResult | ChangesRecorded)]
    assert kinds == [ToolResult, ChangesRecorded]
    (recorded,) = [e for e in events if isinstance(e, ChangesRecorded)]
    assert recorded.record["study_steps"] == ["study_specs"]


async def test_a_change_a_tool_noted_is_streamed_once(engine_db: Session) -> None:
    user = admin_user(engine_db)
    project = add_project(engine_db, user)
    run = add_run(engine_db, project=project, configfile="cfg.yaml")
    run_id = run.id
    toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="t")

    @effects.tool(toolset, touches=frozenset({"runs"}))
    def run_config(ctx: RunContext[TurnDeps], x: int) -> str:
        ctx.deps.turn_changes.note_run(run_id)
        return "pong"

    agent: Agent[TurnDeps, str] = Agent(
        _model("run_config"), toolsets=[toolset], deps_type=TurnDeps
    )

    deps = deps_for(engine_db, user=user, project_row=project)
    async with agent.iter("hi", deps=deps) as run:
        events = [e async for e in _stream(run)]

    recorded = [e for e in events if isinstance(e, ChangesRecorded)]
    assert [r.record["runs"] for r in recorded] == [[str(run_id)]]
    (card_part,) = [
        e.part
        for e in events
        if isinstance(e, NewPart) and isinstance(e.part, ChangeCardPart)
    ]
    assert card_part.live is True
    assert [(r.run_id, r.name) for r in card_part.runs] == [(run_id, "cfg.yaml")]
    assert events.index(recorded[0]) < events.index(NewPart(card_part))


async def test_a_workdir_tool_records_the_paths_it_changed_and_no_others(
    engine_db: Session, tmp_path: Path
) -> None:
    settings_override(mode="server", app={"projects_root": str(tmp_path / "projects")})
    user = admin_user(engine_db)
    project = add_project(engine_db, user)
    project.workflow_sha = "a" * 40
    engine_db.commit()
    wd = clone_seeded(
        project, tmp_path, {"config.yaml": "scenario: base\n", "notes.md": "mine\n"}
    )
    toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="t")

    @effects.tool(toolset, touches=frozenset({"workdir"}))
    def write_file(x: int) -> str:
        (wd / "config.yaml").write_text("scenario: agent\n")
        # The user uploads while the call runs.
        with new_session() as db:
            access = editor_access(db.get(Project, project.id))
            upload_workdir_file(db, access, "upload.md", [b"user\n"])
        return "pong"

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        if len(messages) == 1:
            yield {0: DeltaToolCall(name="write_file", json_args='{"x": 1}')}
        else:
            # Another writer edits while the model thinks, between the tool calls.
            (wd / "notes.md").write_text("user edit\n")
            yield "done"

    agent: Agent[TurnDeps, str] = Agent(
        FunctionModel(stream_function=stream), toolsets=[toolset], deps_type=TurnDeps
    )
    deps = deps_for(
        engine_db,
        user=user,
        project_row=project,
        project=ProjectDirInfo(
            project_id=str(project.id), workdir="", folder_kind="checkout"
        ),
    )

    async with agent.iter("hi", deps=deps) as run:
        events = [e async for e in _stream(run)]

    assert set(deps.turn_changes.paths) == {"config.yaml"}
    recorded = [e.record for e in events if isinstance(e, ChangesRecorded)]
    # Writing while the calls run, so a commit made meanwhile can tell.
    assert [(r["writing"], list(r["paths"])) for r in recorded] == [
        (True, []),
        (False, ["config.yaml"]),
    ]


async def test_a_node_that_fails_leaves_the_turn_untracked_and_not_writing(
    engine_db: Session, tmp_path: Path
) -> None:
    settings_override(mode="server", app={"projects_root": str(tmp_path / "projects")})
    user = admin_user(engine_db)
    project = add_project(engine_db, user)
    project.workflow_sha = "a" * 40
    engine_db.commit()
    clone_seeded(project, tmp_path, {"config.yaml": "scenario: base\n"})
    toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="t")

    @effects.tool(toolset, touches=frozenset({"workdir"}))
    def write_file(x: int) -> str:
        return "pong"

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        yield {0: DeltaToolCall(name="write_file", json_args='{"x": "no"}')}

    agent: Agent[TurnDeps, str] = Agent(
        FunctionModel(stream_function=stream), toolsets=[toolset], deps_type=TurnDeps
    )
    deps = deps_for(
        engine_db,
        user=user,
        project_row=project,
        project=ProjectDirInfo(
            project_id=str(project.id), workdir="", folder_kind="checkout"
        ),
    )
    events: list[TurnSignal] = []

    async def drain() -> None:
        async with agent.iter("hi", deps=deps) as run:
            async for event in _stream(run):
                events.append(event)  # noqa: PERF401 kept up to the raise

    with pytest.raises(UnexpectedModelBehavior):
        await drain()

    record = [e.record for e in events if isinstance(e, ChangesRecorded)][-1]
    assert (record["writing"], record["untracked"]) == (False, True)


async def test_undo_reverts_the_edits_of_the_turn_that_filled_the_project(
    unfilled_deps: TurnDeps, unfilled_env: tuple[Session, User, Project]
) -> None:
    db, _user, project = unfilled_env
    wd = project_dir(project)
    # Written before the fill, so it is no edit of the filled tree.
    (wd / "notes.md").write_text("mine\n")
    session = db.get_one(AgentSession, unfilled_deps.session_id)
    row = add_reply(db, add_prompt(db, session), None, status=MessageStatus.STREAMING)
    unfilled_deps.message_id = row.id

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        # The first edit fills, the second runs on the filled tree.
        edits = [("Snakefile", "rule"), ("config/config.yaml", "run")]
        done = len(messages) // 2
        if done == len(edits):
            yield "done"
            return
        path, old = edits[done]
        args = {"path": path, "old_string": old, "new_string": f"# agent\n{old}"}
        yield {0: DeltaToolCall(name="edit_file", json_args=json.dumps(args))}

    agent: Agent[TurnDeps, str] = Agent(
        FunctionModel(stream_function=stream),
        toolsets=[exec_tools.toolset],
        deps_type=TurnDeps,
    )
    async with agent.iter("hi", deps=unfilled_deps) as run:
        _ = [e async for e in _stream(run)]
    changes = unfilled_deps.turn_changes
    assert not changes.untracked
    assert set(changes.paths) == {"Snakefile", "config/config.yaml"}
    row.turn_changes = changes.to_record()
    db.commit()
    commit_pending(project.id, user_id=None, turn_id=row.id)
    db.refresh(project)

    diff = history.turn_diff(project, [row.id])

    assert diff is not None
    assert [f.path for f in diff.files] == ["Snakefile", "config/config.yaml"]
    restore_paths(project, diff.from_tree, diff.to_tree)
    assert (wd / "Snakefile").read_text() == "rule all:\n    input: []\n"
    assert (wd / "config" / "config.yaml").read_text() == "run: {}\n"
    assert (wd / "notes.md").read_text() == "mine\n"
