"""Run tools dispatch, watch and cancel through the session's services."""

import shutil
import uuid
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from pypsa_app.backend.agent import effects, runs_tools
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.errors import (
    ForbiddenError,
    NotFoundError,
    UnprocessableError,
)
from pypsa_app.backend.models import AgentMessage, MessageStatus, Project, Run
from pypsa_app.backend.schemas.agent import MonitorResponse
from pypsa_app.backend.services.assistant import turn_actions
from pypsa_app.backend.services.assistant.results import (
    AgentRunCancelResponse,
    AgentRunCreatedResponse,
    AgentRunStatusResponse,
)
from pypsa_app.backend.services.assistant.turn_types import ArmedMonitor, MonitorContext
from tests.support.agent import EXEC_TOOLS, bare_deps, run_context, tool_names
from tests.support.agent_monitors import add_run, finish_writing
from tests.support.agent_services import (
    STARTED,
    Stub,
    stub_service,
)
from tests.support.knowledge import FIXTURE_TREE
from tests.support.networks import add_available_network, stamp_run_record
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
    name: str = "config.yaml", subject: uuid.UUID | None = None
) -> MonitorResponse:
    return MonitorResponse(
        id=MONITOR_ID,
        subject_id=subject or uuid.uuid4(),
        name=name,
        state="armed",
        started_at=STARTED,
    )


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
    name: str = "config.yaml",
) -> None:
    deps.monitors = MonitorContext(
        armed=[
            ArmedMonitor(
                id=f"mon-{i}",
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
    backend = {}
    if not exec_on:
        deps.exec = None
        backend = {"backend": "zecm"}

    result = await runs_tools.run_config(
        run_context(deps),
        configfile="config.yaml",
        targets=["all"],
        extra_args=["-p"],
        reference="alpha-base",
        **backend,
    )

    assert dispatch.called
    assert dispatch.kwargs == {
        "configfile": "config.yaml",
        "targets": ["all"],
        "snakemake_args": ["-p"],
        "backend": None if exec_on else "zecm",
        "reference": "alpha-base",
    }
    assert {k: v for k, v in result.items() if k != "ref"} == {
        "run_id": run_id,
        "status": "queued",
        "name": "run-x",
        "monitor_id": str(MONITOR_ID),
    }
    assert deps.halt == "run run-x"
    assert deps.turn_changes.to_record()["runs"] == [run_id]


async def test_run_config_stores_the_turns_record_before_it_dispatches(
    deps: TurnDeps, engine_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine_db.add(
        AgentMessage(
            id=deps.message_id,
            session_id=deps.session_id,
            role="assistant",
            parts={},
            status=MessageStatus.STREAMING,
        )
    )
    engine_db.commit()
    deps.turn_changes.note_paths(["config.yaml"])
    refused = UnprocessableError("stop")
    stub_service(monkeypatch, turn_actions, "start_session_run", raises=refused)

    await runs_tools.run_config(run_context(deps), configfile="config.yaml")

    engine_db.expire_all()
    row = engine_db.get(AgentMessage, deps.message_id)
    assert list(row.turn_changes["paths"]) == ["config.yaml"]


async def test_run_config_surfaces_an_unexpected_exception(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(monkeypatch, turn_actions, "start_session_run", raises=OSError("boom"))

    result = await runs_tools.run_config(run_context(deps), configfile="config.yaml")

    assert result == {"error": "run failed: internal error"}
    assert deps.halt is None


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
    assert "skipped" not in result["compare"]


async def test_get_run_status_says_the_run_has_too_many_networks_to_compare(
    deps: TurnDeps,
    project_row: Project,
    board_run: Run,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _view(monkeypatch, status="COMPLETED")
    for i in range(13):
        stamp_run_record(project_row, board_run, f"m{i}.nc", name=f"m{i}")

    result = await runs_tools.get_run_status(run_context(deps), RUN_ID)

    assert result["compare"] == {
        "members": [],
        "board": [],
        "unconverted": [],
        "skipped": "TOO_MANY_MEMBERS",
    }


async def test_get_run_status_names_the_networks_a_comparison_waits_for(
    deps: TurnDeps,
    engine_db: Session,
    project_row: Project,
    board_run: Run,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _view(monkeypatch, status="COMPLETED")
    finish_writing(engine_db, board_run, "out/a.nc")
    record = add_available_network(engine_db, project_row, "out/a.nc")

    result = await runs_tools.get_run_status(run_context(deps), RUN_ID)

    assert result["compare"]["members"] == []
    assert result["compare"]["unconverted"] == [record]


async def test_get_run_status_of_a_live_run_has_no_compare_section(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _view(monkeypatch, status="RUNNING")

    result = await runs_tools.get_run_status(run_context(deps), RUN_ID)

    assert "compare" not in result


async def test_a_watched_run_read_by_an_uppercase_id_halts(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _arm(deps, RUN_ID)
    _view(monkeypatch, status="RUNNING")

    await runs_tools.get_run_status(run_context(deps), RUN_ID.upper())
    await runs_tools.get_run_status(run_context(deps), RUN_ID.upper())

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
    ("name", "wait", "halt"),
    [
        pytest.param("config.yaml", 600, "run config.yaml", id="run-with-timeout"),
        pytest.param("config.yaml", None, "run config.yaml", id="run-without-timeout"),
    ],
)
async def test_monitor_arms_the_subject_and_halts_naming_it(
    deps: TurnDeps,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    wait: int | None,
    halt: str,
) -> None:
    subject = uuid.uuid4()
    arm = stub_service(
        monkeypatch,
        turn_actions,
        "arm_session_monitor",
        returns=_monitor(name, subject),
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


async def test_monitor_with_a_bad_subject_id_is_an_error() -> None:
    deps = bare_deps()

    result = await runs_tools.monitor(run_context(deps), "unknown-1")

    assert "subject_id" in result["error"]
    assert deps.halt is None


async def test_the_runs_tools_show_without_exec_config(deps: TurnDeps) -> None:
    deps.exec = None

    names = await tool_names(deps)

    assert "get_run_status" in names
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
    assert effects.of(runs_tools.toolset.tools["cancel_run"].tool_def).touches == (
        "runs",
    )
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
