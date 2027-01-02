"""The verdict block of a fired monitor: outcomes, a missing row, task failure."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest

from tests.backend.services.assistant.monitors.helpers import _fired_run_monitor

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from tests.backend.services.assistant.monitors.helpers import MonitorWorld


from contextgraph import Engine, InMemoryStore
from pypsa_app.backend.models import (
    AgentMonitor,
    AgentSession,
    Run,
    RunJobCauseClass,
    RunStatus,
    StudyRun,
)
from pypsa_app.backend.services.assistant import outcomes as outcomes_module
from pypsa_app.backend.services.assistant.graph import chat_graph
from tests.support.agent_monitors import (
    add_run,
    add_study_run,
    finish_writing,
)
from tests.support.networks import add_available_network, add_network
from tests.support.study import study_for

# --- outcomes, verdict block, no row, task failure, early wake ----------------


def _fired_bundle_monitor(
    db: Session,
    *,
    verdict: str | None,
    cause: RunJobCauseClass | None = None,
    monitor_world: MonitorWorld,
) -> AgentMonitor:
    run = add_run(
        db,
        project=monitor_world.project,
        status=RunStatus.FAILED,
        exit_code=1,
        study_id=study_for(db, monitor_world.session).id,
        configfile="bundle.yaml",
    )
    if verdict is not None:
        add_study_run(db, monitor_world.session, run, verdict=verdict, cause=cause)
    return _fired_run_monitor(db, run, monitor_world.session)


def test_a_fired_bundle_monitor_with_no_row_says_no_settlement_recorded(
    db: Session,
    monitor_world: MonitorWorld,
) -> None:
    monitor = _fired_bundle_monitor(db, verdict=None, monitor_world=monitor_world)

    text = outcomes_module.outcome_text(db, monitor)

    assert "Study verdict: infra-error" in text
    assert "Cause: no settlement recorded" in text
    assert "diagnosis(run_id=" in text


def test_verdict_block_renders_the_cause_then_the_fail_lines() -> None:
    row = StudyRun(
        run_id=uuid.uuid4(),
        verdict="fail",
        cause=RunJobCauseClass.SOLVER,
        findings=[{"level": "fail", "code": "network-missing", "msg": "a.nc"}],
    )

    text = outcomes_module.verdict_block(row)

    assert text.splitlines() == [
        "Study verdict: fail",
        "Cause: solver",
        "[FAIL] network-missing: a.nc",
        "-- study-settlement: 0 pass, 0 warn, 1 fail, 0 skip, 0 unchecked",
    ]


def test_verdict_block_of_a_transient_shows_the_job_cause_text() -> None:
    row = StudyRun(
        run_id=uuid.uuid4(),
        verdict="transient",
        cause=RunJobCauseClass.EXTERNAL_TRANSIENT,
        findings=[
            {
                "level": "warn",
                "code": "external-transient",
                "msg": "HTTP 503 from the data host",
            }
        ],
    )

    text = outcomes_module.verdict_block(row)

    assert text.splitlines() == [
        "Study verdict: transient",
        "Cause: HTTP 503 from the data host",
        "[WARN] external-transient: HTTP 503 from the data host",
        "-- study-settlement: 0 pass, 1 warn, 0 fail, 0 skip, 0 unchecked",
    ]


def test_verdict_block_of_a_cancelled_run_shows_its_reason() -> None:
    row = StudyRun(
        run_id=uuid.uuid4(),
        verdict="infra-error",
        findings=[
            {"level": "warn", "code": "run-cancelled", "msg": "cancelled by user"}
        ],
    )

    text = outcomes_module.verdict_block(row)

    assert text.splitlines() == [
        "Study verdict: infra-error",
        "[WARN] run-cancelled: cancelled by user",
        "-- study-settlement: 0 pass, 1 warn, 0 fail, 0 skip, 0 unchecked",
    ]


def test_verdict_block_of_a_pass_has_no_manifest_line_or_findings() -> None:
    row = StudyRun(run_id=uuid.uuid4(), verdict="pass", findings=[])

    assert outcomes_module.verdict_block(row) == "Study verdict: pass"


def test_verdict_block_without_a_row_is_an_infra_error() -> None:
    assert outcomes_module.verdict_block(None).splitlines() == [
        "Study verdict: infra-error",
        "Cause: no settlement recorded",
    ]


def _passed_monitor(
    db: Session, records: list[dict[str, object]], monitor_world: MonitorWorld
) -> AgentMonitor:
    monitor = _fired_bundle_monitor(db, verdict="pass", monitor_world=monitor_world)
    run = db.get(Run, monitor.subject_id)
    run.status = RunStatus.COMPLETED
    monitor.outcome = {"status": "COMPLETED", "exit_code": 0, "records": records}
    db.commit()
    return monitor


def _move_to(db: Session, monitor: AgentMonitor, *path: str) -> None:
    """Walk the monitor's session from chat along `path`, ending on its last node."""
    row = db.get(AgentSession, monitor.session_id)
    # The bundle edge needs the setting on, the change edge off.
    controls = "study_bundle" in path
    engine = Engine(
        chat_graph(),
        InMemoryStore(),
        facts=lambda _, name: controls if name == "study_controls" else True,
    )
    doc = engine.start("chat", session_id=str(row.id))
    step = doc.holder()
    for target in path:
        fields = (
            {"run_id": str(monitor.subject_id)} if target == "study_results" else {}
        )
        step = doc.take_next(step, target, fields)
    row.graph_state = doc.state.model_dump(mode="json")
    db.commit()


_STAGES = {
    "change": ("study_scope", "study_change"),
    "bundle": ("study_scope", "study_bundle"),
    "results": ("study_scope", "study_change", "study_results"),
}
_TAKE_RESULTS = "Take study_results with run {run} to read and report it"
_POINTERS = {
    "change": _TAKE_RESULTS,
    "bundle": _TAKE_RESULTS,
    "results": "Read and report the run, call close_study({run}) once the user is done",
}


def _solved_wake(
    db: Session, stage: str, state: str, error: str | None, world: MonitorWorld
) -> tuple[AgentMonitor, str]:
    record = {"path": "a.nc", "stage": "solved", "state": state, "error": error}
    monitor = _passed_monitor(db, [record], monitor_world=world)
    _move_to(db, monitor, *_STAGES[stage])
    return monitor, outcomes_module.outcome_text(db, monitor)


@pytest.mark.parametrize("stage", _STAGES)
def test_a_ready_solved_record_ends_the_wake_with_the_stage_pointer(
    db: Session, stage: str, monitor_world: MonitorWorld
) -> None:
    monitor, text = _solved_wake(db, stage, "ready", None, monitor_world)

    pointer = _POINTERS[stage].format(run=monitor.subject_id)
    assert text.endswith(f"- a.nc (solved): ready\n\n{pointer}")


@pytest.mark.parametrize("stage", _STAGES)
@pytest.mark.parametrize(
    ("state", "error", "reason"),
    [
        ("failed", "bad nc", "conversion failed"),
        ("converting", None, "still converting"),
    ],
)
def test_a_solved_record_not_ready_says_the_result_cannot_close(
    db: Session,
    stage: str,
    state: str,
    error: str | None,
    reason: str,
    monitor_world: MonitorWorld,
) -> None:
    _, text = _solved_wake(db, stage, state, error, monitor_world)

    detail = f": {error}" if error else ""
    assert f"- a.nc (solved): {state}{detail}\n" in text
    assert "cannot close" in text
    assert reason in text
    assert "close_study" not in text
    assert "Take study_results" not in text


@pytest.mark.parametrize("path", [(), ("study_scope",)])
def test_a_node_without_the_close_edges_gets_no_close_pointer(
    db: Session, path: tuple[str, ...], monitor_world: MonitorWorld
) -> None:
    monitor = _passed_monitor(
        db,
        [{"path": "a.nc", "stage": "solved", "state": "ready", "error": None}],
        monitor_world=monitor_world,
    )
    _move_to(db, monitor, *path)

    text = outcomes_module.outcome_text(db, monitor)

    assert text.endswith("- a.nc (solved): ready")
    assert "close_study" not in text
    assert "Take study_results" not in text


@pytest.mark.parametrize(
    ("count", "sentence"),
    [
        (0, ""),
        (1, ". 1 more is available, describe_network opens one"),
        (2, ". 2 more are available, describe_network opens one"),
    ],
)
def test_the_wake_of_a_run_counts_its_available_networks(
    db: Session, monitor_world: MonitorWorld, count: int, sentence: str
) -> None:
    monitor = _passed_monitor(db, [], monitor_world=monitor_world)
    project = monitor_world.project
    run = db.get(Run, monitor.subject_id)
    ready = add_network(project, name="ready", source_run_id=run.id)
    steps = [f"step{i}.nc" for i in range(count)]
    finish_writing(db, run, *steps)
    # "other.nc" is no output of the run, so the count leaves it out.
    for rel in (*steps, "other.nc"):
        add_available_network(db, project, rel)

    text = outcomes_module.outcome_text(db, monitor)

    line = next(
        row for row in text.splitlines() if row.startswith("Networks from this run")
    )
    assert line == (
        f'Networks from this run: :network{{id="{ready}"}} (ready){sentence}'
    )
