"""Run tools dispatch, watch, cancel and clone through the session's services."""

import shutil
import uuid
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from pypsa_app.backend.agent import clone_tools, runs_tools
from pypsa_app.backend.agent.calls import workflow_not_ready
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.errors import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    UnprocessableError,
)
from pypsa_app.backend.models import Project, Run
from pypsa_app.backend.schemas.agent import MonitorResponse
from pypsa_app.backend.schemas.turn import ArmedMonitor, MonitorContext
from pypsa_app.backend.services.assistant import turn_actions
from pypsa_app.backend.services.assistant.results import (
    AgentRunCancelResponse,
    AgentRunCreatedResponse,
    AgentRunStatusResponse,
    AgentWorkflowClonedResponse,
)
from pypsa_app.backend.services.projects.workflow import WorkflowReadyError
from pypsa_app.backend.workdir.paths import WorkflowNotReadyError
from tests.support.agent import (
    EXEC_TOOLS,
    instructions_text,
    run_context,
    tool_names,
)
from tests.support.agent_monitors import add_run
from tests.support.agent_services import (
    STARTED,
    Stub,
    stub_service,
    stub_workflow,
)
from tests.support.knowledge import FIXTURE_TREE
from tests.support.networks import stamp_run_record
from tests.support.settings import settings_override
from tests.support.workdir import put_file

RUN_ID = "11111111-2222-3333-4444-555555555555"
MONITOR_ID = uuid.UUID("00000000-0000-0000-0000-0000000000a1")


def _run_view(run_id: str, **fields: object) -> AgentRunStatusResponse:
    return AgentRunStatusResponse(
        run_id=uuid.UUID(run_id),
        cancelling=False,
        dispatched_by_session=True,
        **{"status": "RUNNING", **fields},
    )


def _monitor(
    kind: str = "run", name: str = "config.yaml", subject: uuid.UUID | None = None
) -> MonitorResponse:
    return MonitorResponse(
        id=MONITOR_ID,
        kind=kind,
        subject_id=subject or uuid.uuid4(),
        name=name,
        state="armed",
        started_at=STARTED,
    )


def _cloned() -> AgentWorkflowClonedResponse:
    return AgentWorkflowClonedResponse(monitor_id=MONITOR_ID)


@pytest.fixture(autouse=True)
def board_run(engine_db: Session, deps: TurnDeps, project_row: Project) -> Run:
    """The project's run behind `RUN_ID`, so its board reads empty."""
    return add_run(engine_db, project=project_row, run_id=uuid.UUID(RUN_ID))


def _view(monkeypatch: pytest.MonkeyPatch, **fields: object) -> Stub:
    """Serve `session_run_view` as the run of whichever id it is asked for."""
    stub = Stub()

    def serve(*args: object, **kwargs: object) -> AgentRunStatusResponse:
        stub.calls.append((args, kwargs))
        return _run_view(str(args[3]), **fields)

    monkeypatch.setattr(turn_actions, "session_run_view", serve)
    return stub


def _arm(
    deps: TurnDeps,
    *subject_ids: str,
    kind: str = "run",
    name: str = "config.yaml",
) -> None:
    deps.monitors = MonitorContext(
        armed=[
            ArmedMonitor(
                id=f"mon-{i}",
                kind=kind,
                subject_id=subject_id,
                name=name,
                started_at=STARTED,
            )
            for i, subject_id in enumerate(subject_ids)
        ]
    )


@pytest.mark.parametrize("exec_on", [True, False], ids=["with-exec", "without-exec"])
async def test_run_config_dispatches_and_returns_reference(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch, *, exec_on: bool
) -> None:
    run_id = RUN_ID
    dispatch = stub_service(
        monkeypatch,
        turn_actions,
        "start_session_run",
        returns=AgentRunCreatedResponse(
            run_id=uuid.UUID(run_id),
            status="queued",
            name="run-x",
            monitor_id=MONITOR_ID,
        ),
    )
    if not exec_on:
        deps.exec = None

    result = await runs_tools.run_config(
        run_context(deps),
        configfile="config.yaml",
        targets=["all"],
        extra_args=["-p"],
    )

    assert dispatch.called
    assert dispatch.kwargs == {
        "configfile": "config.yaml",
        "targets": ["all"],
        "snakemake_args": ["-p"],
        "backend": None,
    }
    assert {k: v for k, v in result.items() if k != "ref"} == {
        "run_id": run_id,
        "status": "queued",
        "name": "run-x",
        "monitor_id": str(MONITOR_ID),
    }
    assert deps.halt == "run run-x"
    assert deps.turn_changes.to_record()["runs"] == [run_id]


async def test_run_config_surfaces_an_unexpected_exception(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(monkeypatch, turn_actions, "start_session_run", raises=OSError("boom"))

    result = await runs_tools.run_config(run_context(deps), configfile="config.yaml")

    assert result == {"error": "run failed: boom"}
    assert deps.halt is None


@pytest.mark.parametrize(
    ("extra_args", "flag"),
    [(["--unlock"], "--unlock"), (["--profile", "p"], "--profile")],
)
async def test_run_config_refuses_listed_flag_before_dispatch(
    deps: TurnDeps,
    monkeypatch: pytest.MonkeyPatch,
    extra_args: list[str],
    flag: str,
) -> None:
    dispatch = stub_service(monkeypatch, turn_actions, "start_session_run")

    result = await runs_tools.run_config(
        run_context(deps), configfile="config.yaml", extra_args=extra_args
    )

    assert flag in result["error"]
    assert not dispatch.called


async def test_get_run_status_passes_through_fields(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = RUN_ID
    view = stub_service(
        monkeypatch,
        turn_actions,
        "session_run_view",
        returns=_run_view(
            run_id,
            status="running",
            jobs_finished=2,
            total_job_count=10,
            failed_jobs=[
                {"snakemake_job_id": 4, "rule": "r", "traceback": "Traceback"}
            ],
        ),
    )

    result = await runs_tools.get_run_status(run_context(deps), run_id)

    assert view.args[3] == uuid.UUID(run_id)
    assert view.kwargs == {"log_lines": 0, "job": None}
    assert result["status"] == "running"
    assert result["jobs_finished"] == 2
    assert result["total_job_count"] == 10
    assert result["failed_jobs"][0]["snakemake_job_id"] == 4
    assert result["failed_jobs"][0]["traceback"] == "Traceback"


CARD = """\
id: grids
title: Grid inputs
files:
- path: resources/{run}/regions.geojson
  source: geometry
  shows: The regions of the run.
  question: Which regions?
  query: {}
  board:
  - slug: regions
    title: Regions
"""


@pytest.fixture
def folder_run(
    tmp_path: Path, project_row: Project, board_run: Run, engine_db: Session
) -> Run:
    """The run, in a project bound to a model whose run folder is `alpha-base`."""
    root = tmp_path / "knowledge"
    shutil.copytree(FIXTURE_TREE, root)
    (root / "models" / "alpha" / "inputs" / "grids.yaml").write_text(CARD)
    settings_override(app={"knowledge_dir": str(root), "default_model": "alpha"})
    project_row.model_id = "alpha"
    board_run.config_snapshot = "run:\n  name: alpha-base\n"
    engine_db.commit()
    return board_run


async def test_get_run_status_lists_the_inputs_board_of_the_runs_folder(
    deps: TurnDeps,
    folder_run: Run,
    project_row: Project,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _view(monkeypatch)
    put_file(project_row, "resources/alpha-base/regions.geojson")

    result = await runs_tools.get_run_status(run_context(deps), RUN_ID)

    assert result["run_folder"] == "alpha-base"
    assert result["board"] == [
        {"entry_id": "regions", "title": "Regions", "origin": "catalogue"}
    ]


async def test_get_run_status_has_an_empty_board_without_a_run_folder(
    deps: TurnDeps, board_run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    _view(monkeypatch)

    result = await runs_tools.get_run_status(run_context(deps), RUN_ID)

    assert result["run_folder"] is None
    assert result["board"] == []


async def test_get_run_status_has_an_empty_board_when_the_inputs_are_not_found(
    deps: TurnDeps, folder_run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    _view(monkeypatch)

    result = await runs_tools.get_run_status(run_context(deps), RUN_ID)

    assert result["run_folder"] == "alpha-base"
    assert result["board"] == []
    assert result["error"] is None
    assert result["status"] == "RUNNING"


async def test_get_run_status_lists_the_compare_members_and_board(
    deps: TurnDeps,
    project_row: Project,
    board_run: Run,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _view(monkeypatch, status="COMPLETED")
    for i in range(2):
        stamp_run_record(project_row, board_run, f"m{i}.nc", name=f"m{i}")

    result = await runs_tools.get_run_status(run_context(deps), RUN_ID)

    members = result["compare"]["members"]
    assert [m["label"] for m in members] == ["m0", "m1"]
    assert all(m["scenario"] is None and m["horizon"] is None for m in members)
    assert [f["title"] for f in result["compare"]["board"]]


async def test_get_run_status_of_a_live_run_has_no_compare_section(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _view(monkeypatch, status="RUNNING")

    result = await runs_tools.get_run_status(run_context(deps), RUN_ID)

    assert "compare" not in result


@pytest.mark.parametrize(
    "read_as",
    [
        pytest.param(RUN_ID, id="canonical"),
        pytest.param(RUN_ID.upper(), id="uppercase"),
    ],
)
async def test_get_run_status_monitored_and_running_halts(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch, read_as: str
) -> None:
    """A monitored running run halts instead of reporting, so the model won't poll."""
    _arm(deps, RUN_ID)
    _view(monkeypatch, status="RUNNING")

    await runs_tools.get_run_status(run_context(deps), read_as)
    await runs_tools.get_run_status(run_context(deps), read_as)

    assert deps.halt == "run config.yaml"


async def test_get_run_status_first_watched_read_is_free_then_halts(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = RUN_ID
    _arm(deps, run_id)
    _view(monkeypatch, status="RUNNING")

    first = await runs_tools.get_run_status(run_context(deps), run_id)

    assert deps.halt is None
    assert first["hint"] == (
        "the run is still going; act on this now, a second read of it ends the turn"
    )

    await runs_tools.get_run_status(run_context(deps), run_id)

    assert deps.halt == "run config.yaml"


async def test_get_run_status_each_watched_run_gets_one_free_read(
    engine_db: Session,
    deps: TurnDeps,
    project_row: Project,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a = RUN_ID
    b = "66666666-2222-3333-4444-555555555555"
    add_run(engine_db, project=project_row, run_id=uuid.UUID(b))
    _arm(deps, a, b)
    _view(monkeypatch, status="RUNNING")

    await runs_tools.get_run_status(run_context(deps), a)
    await runs_tools.get_run_status(run_context(deps), b)

    assert deps.halt is None
    assert deps.run_reads == {a, b}


@pytest.mark.parametrize(
    ("forwarded", "expected"),
    [
        pytest.param({"log_lines": 40}, {"log_lines": 40, "job": None}, id="log-lines"),
        pytest.param({"job": 7}, {"log_lines": 0, "job": 7}, id="job"),
    ],
)
async def test_get_run_status_forwards_log_lines_and_job(
    deps: TurnDeps,
    monkeypatch: pytest.MonkeyPatch,
    forwarded: dict,
    expected: dict,
) -> None:
    view = _view(monkeypatch, status="FAILED")

    await runs_tools.get_run_status(run_context(deps), RUN_ID, **forwarded)

    assert view.kwargs == expected


async def test_get_run_status_unmonitored_and_running_hints_without_halting(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unmonitored running run stays reportable and points at monitor()."""
    run_id = RUN_ID
    _view(monkeypatch, status="RUNNING", error=None)

    result = await runs_tools.get_run_status(run_context(deps), run_id)

    assert deps.halt is None
    assert result["hint"] == f"call monitor({run_id}) to be woken when it settles"


async def test_get_run_status_passive_never_halts_or_points_at_monitor(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A subagent's read of a monitored running run neither halts nor hints."""
    run_id = RUN_ID
    _arm(deps, run_id)
    _view(monkeypatch, status="RUNNING")

    result = await runs_tools.get_run_status_impl(deps, run_id, passive=True)

    assert deps.halt is None
    assert "monitor" not in result["hint"]


async def test_get_run_status_terminal_neither_halts_nor_hints(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = RUN_ID
    _arm(deps, run_id)
    _view(monkeypatch, status="COMPLETED")

    result = await runs_tools.get_run_status(run_context(deps), run_id)

    assert deps.halt is None
    assert "hint" not in result


async def test_get_run_status_surfaces_404_as_readable_error(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = RUN_ID
    stub_service(
        monkeypatch,
        turn_actions,
        "session_run_view",
        raises=NotFoundError("Run not found."),
    )

    result = await runs_tools.get_run_status(run_context(deps), run_id)

    assert "error" in result
    assert "not found" in result["error"].lower()


async def test_get_run_status_with_a_bad_run_id_is_an_error(deps: TurnDeps) -> None:
    result = await runs_tools.get_run_status(run_context(deps), "not-a-uuid")

    assert "run_id" in result["error"]


@pytest.mark.parametrize(
    ("kind", "name", "wait", "halt"),
    [
        pytest.param(
            "run", "config.yaml", 600, "run config.yaml", id="run-with-timeout"
        ),
        pytest.param(
            "clone", "workflow clone", None, "the workflow clone", id="workflow-clone"
        ),
    ],
)
async def test_monitor_arms_the_subject_and_halts_naming_it(
    deps: TurnDeps,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    name: str,
    wait: int | None,
    halt: str,
) -> None:
    subject = uuid.uuid4()
    arm = stub_service(
        monkeypatch,
        turn_actions,
        "arm_session_monitor",
        returns=_monitor(kind, name, subject),
    )

    result = await runs_tools.monitor(
        run_context(deps), str(subject), **({"timeout": wait} if wait else {})
    )

    assert arm.kwargs == {"subject_id": subject, "timeout": wait}
    assert result["id"] == str(MONITOR_ID)
    assert deps.halt == halt


async def test_monitor_surfaces_error(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch,
        turn_actions,
        "arm_session_monitor",
        raises=NotFoundError("Run not found."),
    )

    result = await runs_tools.monitor(run_context(deps), str(uuid.uuid4()))

    assert result == {"error": "Run not found."}
    assert deps.halt is None


async def test_monitor_with_a_bad_subject_id_is_an_error(deps: TurnDeps) -> None:
    result = await runs_tools.monitor(run_context(deps), "unknown-1")

    assert "subject_id" in result["error"]
    assert deps.halt is None


async def test_clone_workflow_dispatches_and_returns_pending(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A successful dispatch keeps the turn alive while the armed monitor waits."""
    clone = stub_service(
        monkeypatch, turn_actions, "clone_session_workflow", returns=_cloned()
    )

    result = await clone_tools.clone_workflow(
        run_context(deps), url="http://repo", ref="main"
    )

    assert clone.kwargs == {"workflow": "http://repo", "ref": "main"}
    assert result == {
        "status": "cloning",
        "monitor_id": str(MONITOR_ID),
    }
    assert deps.halt is None
    assert "clone_workflow" in await tool_names(deps)
    assert deps.monitors is not None
    armed = deps.monitors.armed
    assert [(m.id, m.kind, m.name) for m in armed] == [
        (str(MONITOR_ID), "clone", "workflow clone")
    ]


async def test_clone_dispatch_arms_the_checkout_gate_same_turn(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The armed monitor is recorded on the turn, so a checkout tool halts on it."""
    stub_service(monkeypatch, turn_actions, "clone_session_workflow", returns=_cloned())
    stub_workflow(monkeypatch, status="cloning")

    await clone_tools.clone_workflow(run_context(deps), url="http://repo")
    result = await workflow_not_ready(deps)

    assert "error" in result
    assert deps.halt == "the workflow clone"


async def test_clone_workflow_repeat_reports_ready(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch,
        turn_actions,
        "clone_session_workflow",
        raises=WorkflowReadyError(),
    )

    result = await clone_tools.clone_workflow(run_context(deps))

    assert result["status"] == "ready"
    assert "error" not in result
    assert deps.halt is None
    assert "clone_workflow" in await tool_names(deps)


async def test_clone_workflow_already_in_progress_halts_on_the_armed_monitor(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A clone already running defers to workflow_not_ready and halts on its monitor."""
    _arm(deps, "project-1", kind="clone", name="workflow clone")
    stub_service(
        monkeypatch,
        turn_actions,
        "clone_session_workflow",
        raises=WorkflowNotReadyError(),
    )
    stub_workflow(monkeypatch, status="cloning")

    result = await clone_tools.clone_workflow(run_context(deps), url="http://other")

    assert "error" in result
    assert result.get("status") != "ready"
    assert deps.halt == "the workflow clone"


async def test_clone_workflow_already_in_progress_then_landed_says_retry(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A clone landing between the refusal and the follow-up read says to retry."""
    stub_service(
        monkeypatch,
        turn_actions,
        "clone_session_workflow",
        raises=WorkflowNotReadyError(),
    )
    stub_workflow(monkeypatch, status="ready")

    result = await clone_tools.clone_workflow(run_context(deps), url="http://other")

    assert result == {"error": "workflow clone just landed, retry the call"}
    assert deps.halt is None


@pytest.mark.parametrize(
    ("exc", "message"),
    [
        pytest.param(
            ConflictError("a clone is already running"),
            "a clone is already running",
            id="conflict",
        ),
        pytest.param(
            UnprocessableError("workflow must be an http(s) git URL"),
            "workflow must be an http(s) git URL",
            id="unprocessable",
        ),
    ],
)
async def test_clone_workflow_returns_a_refusal_as_an_error(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch, exc: Exception, message: str
) -> None:
    stub_service(monkeypatch, turn_actions, "clone_session_workflow", raises=exc)

    result = await clone_tools.clone_workflow(run_context(deps), url="http://repo")

    assert result == {"error": message}


@pytest.mark.parametrize(
    ("kwargs", "workflow", "ref"),
    [
        pytest.param({"model": "pypsa-eur"}, "pypsa-eur", None, id="model"),
        pytest.param({"model": "pypsa-brand-new"}, "pypsa-brand-new", None, id="new"),
        pytest.param(
            {"url": "http://repo", "ref": "main"}, "http://repo", "main", id="url"
        ),
        pytest.param({}, None, None, id="default"),
    ],
)
async def test_clone_workflow_forwards_the_model_or_url_as_the_workflow(
    deps: TurnDeps,
    monkeypatch: pytest.MonkeyPatch,
    kwargs: dict,
    workflow: str | None,
    ref: str | None,
) -> None:
    clone = stub_service(
        monkeypatch, turn_actions, "clone_session_workflow", returns=_cloned()
    )

    result = await clone_tools.clone_workflow(run_context(deps), **kwargs)

    assert clone.kwargs == {"workflow": workflow, "ref": ref}
    assert result == {"status": "cloning", "monitor_id": str(MONITOR_ID)}


async def test_clone_workflow_model_and_url_both_set_errors_without_a_call(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone = stub_service(monkeypatch, turn_actions, "clone_session_workflow")

    result = await clone_tools.clone_workflow(
        run_context(deps), model="pypsa-eur", url="http://repo"
    )

    assert result == {"error": "pass model or url, not both"}
    assert not clone.called


async def test_clone_workflow_visible_without_exec_config(deps: TurnDeps) -> None:
    """clone_workflow only queues an app-owned clone, so it shows without exec."""
    deps.exec = None

    names = await tool_names(deps)

    assert "clone_workflow" in names
    assert names & EXEC_TOOLS == set()
    assert {"list_networks", "save_document"} <= names


async def test_cancel_run_returns_the_body_and_never_halts(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = RUN_ID
    cancel = stub_service(
        monkeypatch,
        turn_actions,
        "cancel_session_run_action",
        returns=AgentRunCancelResponse(
            run_id=uuid.UUID(run_id),
            status="CANCELLED",
            cancelled=True,
            cancelling=False,
        ),
    )

    result = await runs_tools.cancel_run(run_context(deps), run_id)

    assert cancel.args[3] == uuid.UUID(run_id)
    assert result["cancelled"] is True
    assert deps.halt is None
    assert "write_file" in await tool_names(deps)
    assert "cancel_run" in await tool_names(deps)


async def test_cancel_run_refusal_comes_back_as_an_error(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = RUN_ID
    stub_service(
        monkeypatch,
        turn_actions,
        "cancel_session_run_action",
        raises=ForbiddenError("not yours"),
    )

    result = await runs_tools.cancel_run(run_context(deps), run_id)

    assert result == {"error": "not yours"}
    assert deps.halt is None


async def test_a_filled_turn_has_no_clone_tool(deps: TurnDeps) -> None:
    deps.project = deps.project.model_copy(update={"source_state": "filled"})

    assert "clone_workflow" not in await tool_names(deps)


async def test_an_unfilled_turn_clones_only_another_source(deps: TurnDeps) -> None:
    deps.project = deps.project.model_copy(update={"source_state": "unfilled"})

    assert "clone_workflow" in await tool_names(deps)
    text = await instructions_text(deps)
    assert "only when the user asks for a different source" in text
    assert "A missing config/ tree means the workflow clone is not ready" not in text


async def test_a_clone_on_an_unfilled_turn_arms_the_checkout_gate(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The clone detached the template, so a checkout tool waits for the clone."""
    deps.project = deps.project.model_copy(update={"source_state": "unfilled"})
    stub_service(monkeypatch, turn_actions, "clone_session_workflow", returns=_cloned())
    stub_workflow(monkeypatch, status="cloning")

    await clone_tools.clone_workflow(run_context(deps), url="http://repo")
    await workflow_not_ready(deps)

    assert deps.halt == "the workflow clone"


async def test_an_unbound_turn_still_has_the_clone_tool(deps: TurnDeps) -> None:
    assert deps.project.source_state is None
    assert "clone_workflow" in await tool_names(deps)
