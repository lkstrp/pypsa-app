"""The loop's SSE events: the tool results and events."""

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from pypsa_app.backend.agent import calls, charts_tools
from pypsa_app.backend.errors import (
    ForbiddenError,
    NotFoundError,
    UnprocessableError,
)
from pypsa_app.backend.models import (
    AgentMessage,
    ProjectRole,
    RunStatus,
)
from pypsa_app.backend.schemas.agent import ChartPart, DocumentRefPart
from pypsa_app.backend.schemas.charts import (
    ChartLint,
    ChartRenderResponse,
    StatisticsChart,
    TableData,
)
from pypsa_app.backend.schemas.documents import (
    ReportBody,
    ReportDocumentResponse,
    VersionInfo,
)
from pypsa_app.backend.schemas.project import WorkflowStatusResponse
from pypsa_app.backend.schemas.turn import (
    ProjectDirInfo,
)
from pypsa_app.backend.services.assistant import document_actions, turn_actions
from pypsa_app.backend.services.assistant.results import (
    AgentBundleSubmitResponse,
    AgentDocument,
    AgentRunCancelResponse,
)
from pypsa_app.backend.services.assistant.turn_sink import (
    History,
    MonitorsChanged,
    NewPart,
    ToolResult,
)
from pypsa_app.backend.services.documents.service import DocumentConflictError
from tests.backend.agent.loop.helpers import (
    CHAT,
    MONITOR_ID,
    PROJECT_ID,
    RUN_ID,
    SESSION_ID,
    USER_ID,
    _created,
    _exec_request,
    _request,
)
from tests.support.agent import collect_events, make_turn, of
from tests.support.agent_llm import patch_build_model
from tests.support.agent_services import stub_service
from tests.support.fakes.executor import RecordingExecutor


async def test_usage_carries_cache_token_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def stream_model(messages, info: AgentInfo):
        yield "Hello "
        yield "there"

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(_request())

    assert of(events, History)


RID = uuid.UUID("8a3a2e6e-0000-0000-0000-000000000000")


def _ref_parts(events: list) -> list[DocumentRefPart]:
    """The document-ref parts the events add."""
    return [e.part for e in of(events, NewPart) if isinstance(e.part, DocumentRefPart)]


def _touched(events: list) -> list:
    return of(events, ToolResult)[0].touched


async def _report_turn(
    monkeypatch: pytest.MonkeyPatch, calls: list[tuple[str, dict]]
) -> list:
    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            yield {
                i: DeltaToolCall(name=n, json_args=json.dumps(a))
                for i, (n, a) in enumerate(calls)
            }
        else:
            yield "Done."

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    return await collect_events(_request())


def _saved() -> AgentDocument:
    return AgentDocument(
        document_id=RID,
        kind="report",
        name="Findings",
        slug="findings",
        address=f"report:{RID}@2",
        version=2,
        body={"markdown": "## A\nx"},
    )


async def test_save_document_touches_documents_and_emits_a_chip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_service(
        monkeypatch, document_actions, "save_document_action", returns=_saved()
    )
    events = await _report_turn(
        monkeypatch,
        [("save_document", {"version": 1, "body": {"markdown": "## A\nx"}})],
    )
    assert _touched(events) == ["boards", "documents", "project-contents"]
    assert [(p.document_id, p.kind, p.name, p.version) for p in _ref_parts(events)] == [
        (RID, "report", "Findings", 2)
    ]


@pytest.mark.parametrize(
    ("action", "returns", "call"),
    [
        pytest.param(
            "edit_report_action",
            (_saved(), False),
            ("edit_report", {"old_string": "x", "new_string": "x"}),
            id="edit",
        ),
        pytest.param(
            "save_document_action",
            _saved(),
            ("save_document", {"version": 2, "body": {"markdown": "## A\nx"}}),
            id="save",
        ),
    ],
)
async def test_a_write_that_saves_no_version_emits_no_document_ref(
    monkeypatch: pytest.MonkeyPatch, action: str, returns: object, call: tuple
) -> None:
    stub_service(monkeypatch, document_actions, action, returns=returns)
    assert not _ref_parts(await _report_turn(monkeypatch, [call]))


async def test_edit_report_422_emits_no_document_ref(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_service(
        monkeypatch,
        document_actions,
        "edit_report_action",
        raises=UnprocessableError("Snippet not found."),
    )
    events = await _report_turn(
        monkeypatch, [("edit_report", {"old_string": "q", "new_string": "y"})]
    )
    assert not _ref_parts(events)
    assert "not found" in of(events, ToolResult)[0].summary


async def test_save_document_409_surfaces_current_and_emits_no_document_ref(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    current = ReportDocumentResponse(
        id=RID,
        project_id=RID,
        kind="report",
        name="R",
        slug="r",
        address=f"report:{RID}",
        listed=True,
        version=VersionInfo(
            number=3,
            author=None,
            by_assistant=False,
            chat=None,
            created_at=datetime(2024, 1, 1, tzinfo=UTC),
        ),
        effective_role=ProjectRole.EDITOR,
        created_at=datetime(2024, 1, 1, tzinfo=UTC),
        updated_at=datetime(2024, 1, 1, tzinfo=UTC),
        body=ReportBody(markdown="server copy"),
    )
    stub_service(
        monkeypatch,
        document_actions,
        "save_document_action",
        raises=DocumentConflictError(current),
    )
    events = await _report_turn(
        monkeypatch,
        [("save_document", {"version": 1, "body": {"markdown": "mine"}})],
    )

    assert not _ref_parts(events)
    summary = of(events, ToolResult)[0].summary
    assert "server copy" in summary
    assert "The document changed since you opened it." in summary


async def _run_config_turn(
    monkeypatch: pytest.MonkeyPatch, args: dict, request=None
) -> tuple[list, list[list[str]]]:
    """Drive one turn whose model calls run_config with `args`, then answers."""
    tools_on_retry: list[list[str]] = []

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            yield {0: DeltaToolCall(name="run_config", json_args=json.dumps(args))}
        else:
            tools_on_retry.append([t.name for t in info.function_tools])
            yield "Done."

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    return await collect_events(request or _exec_request()), tools_on_retry


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        pytest.param(
            {"configfile": "config.yaml"},
            {
                "configfile": "config.yaml",
                "targets": None,
                "snakemake_args": None,
                "backend": None,
            },
            id="configfile-only",
        ),
        pytest.param(
            {"configfile": "config.yaml", "backend": "zecm"},
            {
                "configfile": "config.yaml",
                "targets": None,
                "snakemake_args": None,
                "backend": "zecm",
            },
            id="named-backend",
        ),
        pytest.param(
            {"configfile": "config.yaml", "backend": "zecm", "targets": ["all"]},
            {
                "configfile": "config.yaml",
                "targets": ["all"],
                "snakemake_args": None,
                "backend": "zecm",
            },
            id="named-backend-with-targets",
        ),
    ],
)
async def test_run_config_posts_the_route_kwargs_and_yields_a_tool_result(
    monkeypatch: pytest.MonkeyPatch, args: dict, expected: dict
) -> None:
    route = stub_service(
        monkeypatch, turn_actions, "start_session_run", returns=_created("run-x")
    )

    events, _ = await _run_config_turn(monkeypatch, args)

    assert route.kwargs == expected
    assert of(events, ToolResult)
    assert len(of(events, MonitorsChanged)) == 1


@pytest.mark.parametrize(
    ("error", "args"),
    [
        pytest.param(
            ForbiddenError("You don't have access to the requested backend"),
            {"configfile": "config.yaml", "backend": "nope"},
            id="backend-refused",
        ),
        pytest.param(
            NotFoundError("workflow has no config/does-not-exist.yaml"),
            {"configfile": "config/does-not-exist.yaml"},
            id="unknown-configfile",
        ),
    ],
)
async def test_a_refused_run_config_is_an_error_result_without_a_halt(
    monkeypatch: pytest.MonkeyPatch, error: Exception, args: dict
) -> None:
    stub_service(monkeypatch, turn_actions, "start_session_run", raises=error)

    events, tools_on_retry = await _run_config_turn(monkeypatch, args)

    assert str(error) in of(events, ToolResult)[0].summary
    assert not of(events, MonitorsChanged)
    # A halted turn strips every tool from the model's next request.
    assert "run_config" in tools_on_retry[0]


async def test_cancel_run_result_carries_the_runs_resource(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_service(
        monkeypatch,
        turn_actions,
        "cancel_session_run_action",
        returns=AgentRunCancelResponse(
            run_id=uuid.uuid4(), status="CANCELLED", cancelled=True, cancelling=False
        ),
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"run_id": str(uuid.uuid4())})
            yield {0: DeltaToolCall(name="cancel_run", json_args=args)}
        else:
            yield "Cancelled."

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(_exec_request())

    assert of(events, ToolResult)[0].touched == ["runs"]


async def test_run_config_available_without_exec_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """run_config is gated on project presence only, so it works in light mode
    (no exec config) as well as study."""
    stub_service(monkeypatch, turn_actions, "start_session_run", returns=_created())
    project = ProjectDirInfo(
        project_id=str(PROJECT_ID),
        workflow_url="http://repo",
        workdir="/nonexistent/projects/dead0000-0000-0000-0000-000000000000",
    )
    request = make_turn(
        session_id=SESSION_ID,
        user_id=USER_ID,
        project_id=PROJECT_ID,
        prompt="run the workflow",
        model=CHAT,
        project=project,
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"configfile": "config.yaml"})
            yield {0: DeltaToolCall(name="run_config", json_args=args)}
        else:
            yield "Dispatched."

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(request)

    result = of(events, ToolResult)[0]
    assert str(RUN_ID) in result.summary


async def test_submit_bundle_summary_names_the_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_service(
        monkeypatch,
        turn_actions,
        "submit_session_bundle",
        returns=AgentBundleSubmitResponse(
            run_id=RUN_ID,
            name="bundle-run-1",
            status=RunStatus.QUEUED,
            configfile=".pypsa-app/sessions/s1/runs/1/config.yaml",
            targets=["results/networks/base_s.nc"],
            monitor_id=MONITOR_ID,
        ),
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            yield {0: DeltaToolCall(name="submit_bundle", json_args="{}")}
        else:
            yield "Bundle dispatched."

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(_exec_request(node_id="study_bundle"))

    result = of(events, ToolResult)[0]
    assert str(RUN_ID) in result.summary
    assert len(of(events, MonitorsChanged)) == 1


async def test_dry_run_yields_a_tool_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = ProjectDirInfo(
        project_id=str(PROJECT_ID),
        workflow_url="http://repo",
        workdir="/nonexistent/projects/dead0000-0000-0000-0000-000000000000",
    )
    stub_service(
        monkeypatch,
        calls,
        "workflow_status",
        returns=WorkflowStatusResponse(status="absent", error="No source here."),
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"configfile": "config.yaml"})
            yield {0: DeltaToolCall(name="dry_run", json_args=args)}
        else:
            yield "Dry run done."

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(_exec_request(project))

    assert of(events, ToolResult)


async def test_turn_events_uses_the_injected_executor(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`executor=` overrides TurnDeps' default LocalExecutor for the whole turn."""
    project = ProjectDirInfo(
        project_id=str(PROJECT_ID), workflow_url="http://repo", workdir=str(tmp_path)
    )
    executor = RecordingExecutor()

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"command": "echo hi"})
            yield {0: DeltaToolCall(name="run_shell", json_args=args)}
        else:
            yield "done"

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(_exec_request(project), executor=executor)

    assert [c.argv for c in executor.calls] == [["/bin/sh", "-c", "echo hi"]]


async def test_create_chart_emits_chart_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, engine_db
) -> None:
    project_dir = tmp_path / "projects" / str(PROJECT_ID)
    project_dir.mkdir(parents=True)
    definition = {
        "source": "statistics",
        "form": "bar",
        "query": {"metric": "optimal_capacity"},
        "networks": ["n1"],
        "facet": None,
    }
    lint = ChartLint(
        x="carrier",
        series=None,
        series_count=0,
        points=3,
        unit="GW",
        notes=[],
        facet=None,
        panels=1,
    )
    route = stub_service(
        monkeypatch,
        charts_tools,
        "render_chart_written",
        returns=ChartRenderResponse.model_construct(
            definition=StatisticsChart.model_validate(definition),
            spec=None,
            data=TableData.model_construct(columns=["carrier"], rows=[["wind"]]),
            networks=[],
            title="Capacity mix",
            lint=lint,
        ),
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"definition": definition})
            yield {0: DeltaToolCall(name="create_chart", json_args=args)}
        else:
            yield "Here is the chart."

    request = make_turn(
        session_id=SESSION_ID,
        user_id=USER_ID,
        project_id=PROJECT_ID,
        prompt="chart the capacity mix",
        model=CHAT,
        project=ProjectDirInfo(
            project_id=str(PROJECT_ID),
            workflow_url="http://repo",
            workdir=str(project_dir),
        ),
    )

    engine_db.add(
        AgentMessage(
            id=request.message_id, session_id=SESSION_ID, role="assistant", parts={}
        )
    )
    engine_db.commit()
    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(request)

    charts = [e.part for e in of(events, NewPart) if isinstance(e.part, ChartPart)]
    assert route.called
    assert len(charts) == 1
    created = charts[0]
    assert created.address.endswith("@1")
    assert created.project_id == PROJECT_ID
    assert created.title == "Optimal capacity"
    assert "lint" not in created.model_dump()
