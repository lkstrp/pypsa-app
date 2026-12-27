"""End-to-end watch scenarios over the real monitor service with fake runs."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

import pytest

from contextgraph import Outcome
from pypsa_app.backend.agent.next_tools import _held_handles
from pypsa_app.backend.database import begin_write
from pypsa_app.backend.models import (
    AgentMessage,
    AgentMonitor,
    AgentSession,
    MonitorState,
    Run,
    RunStatus,
    utcnow,
)
from pypsa_app.backend.services.assistant import side_branch, watch
from pypsa_app.backend.services.assistant.graph import (
    chat_engine,
    chat_graph,
    current_step,
)
from pypsa_app.backend.services.assistant.monitors import arm_by_subject
from pypsa_app.backend.services.assistant.session_log import MemorySessionLog
from pypsa_app.backend.services.runs.status import transition
from tests.support.agent import evaluate_monitors, open_interactive
from tests.support.agent_monitors import (
    add_run,
    add_session,
    complete_open_rows,
    fail_job,
    landing_of,
    make_ready,
    open_watches,
    report_of,
    session_rows,
    turn_jobs,
)
from tests.support.jobs import drain_jobs
from tests.support.tracing import finished, fresh_telemetry, tracing
from tests.support.users import add_project, add_user, editor_access

if TYPE_CHECKING:
    import uuid
    from typing import Any

    from fastapi import FastAPI
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project


_fresh_telemetry = pytest.fixture(autouse=True)(fresh_telemetry)


def _watch_spans(exporter: InMemorySpanExporter) -> list[dict[str, Any]]:
    spans = finished(exporter)
    assert all(s.name == "node:watch" and s.parent is None for s in spans)
    return [dict(s.attributes) for s in spans]


def _assert_armed(span: dict[str, Any], session: AgentSession, branch_id: str) -> None:
    assert span["pypsa_app.session_id"] == str(session.id)
    assert span["pypsa_app.branch_id"] == branch_id
    assert span["pypsa_app.step_status"] == "waiting"
    assert span["pypsa_app.blocking"] is False
    assert "pypsa_app.outcome" not in span
    assert "pypsa_app.message_id" not in span


def _assert_ended(span: dict[str, Any], armed: dict[str, Any], outcome: str) -> None:
    assert span["pypsa_app.step_id"] == armed["pypsa_app.step_id"]
    assert span["pypsa_app.step_status"] == "closed"
    assert span["pypsa_app.outcome"] == outcome


def _armed(
    db: Session,
    status: RunStatus = RunStatus.RUNNING,
    timeout: timedelta | None = None,
) -> tuple[AgentSession, Project, Run, AgentMonitor]:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=status, exit_code=None)
    monitor = arm_by_subject(
        db,
        access=editor_access(project, user),
        session=session,
        subject_id=run.id,
        timeout=timeout,
    )
    assert monitor.branch_id is not None
    assert open_watches(db, session) == [monitor.branch_id]
    db.commit()  # end the read transaction, the tick and the jobs write
    return session, project, run, monitor


def _move(db: Session, run_id: uuid.UUID, status: RunStatus, **fields: int) -> None:
    transition(db, run_id, status, **fields)
    db.commit()


def _assert_delivered(
    db: Session, session: AgentSession, branch_id: str, wake: str
) -> AgentMessage:
    """One event row and one queued reply, the report on the row's own step."""
    report = report_of(db, session, branch_id)
    assert report is not None
    assert report.outcome == Outcome.DONE
    assert report.fields["wake"] == wake
    event, reply = session_rows(db, session)
    assert (event.role, reply.role, reply.status) == ("event", "assistant", "queued")
    assert event.step_id == landing_of(db, session, branch_id)
    assert turn_jobs(db) == 1
    return event


async def test_a_fired_run_reports_done_on_the_holder_and_queues_one_turn(
    app: FastAPI, db: Session
) -> None:
    session, _project, run, monitor = _armed(db)
    branch_id = monitor.branch_id
    _move(db, run.id, RunStatus.COMPLETED, exit_code=0)

    await evaluate_monitors(MemorySessionLog())
    assert drain_jobs(kinds=("delivery",)) == 1

    _assert_delivered(db, session, branch_id, "fired")
    assert landing_of(db, session, branch_id) == current_step(db, session.id)
    assert open_watches(db, session) == []


async def test_an_expired_deadline_reports_expired_and_queues_a_turn(
    app: FastAPI, db: Session
) -> None:
    session, _project, _run, monitor = _armed(db, timeout=timedelta(hours=1))
    branch_id = monitor.branch_id
    monitor.deadline = utcnow() - timedelta(minutes=1)
    db.commit()

    await evaluate_monitors(MemorySessionLog())
    assert drain_jobs(kinds=("delivery",)) == 1

    db.refresh(monitor)
    assert monitor.state == MonitorState.EXPIRED
    _assert_delivered(db, session, branch_id, "expired")
    assert open_watches(db, session) == []


async def test_an_early_wake_re_arms_and_the_fire_reports_on_the_new_branch(
    app: FastAPI, db: Session
) -> None:
    session, _project, run, monitor = _armed(db)
    first = monitor.branch_id
    fail_job(db, run)

    await evaluate_monitors(MemorySessionLog())
    assert drain_jobs(kinds=("delivery",)) == 1

    _assert_delivered(db, session, first, "early")
    db.refresh(monitor)
    second = monitor.branch_id
    assert monitor.state == MonitorState.ARMED
    assert second not in (None, first)
    assert open_watches(db, session) == [second]
    assert report_of(db, session, second) is None

    complete_open_rows(db, session)
    _move(db, run.id, RunStatus.FAILED, exit_code=1)
    await evaluate_monitors(MemorySessionLog())
    assert drain_jobs(kinds=("delivery",)) == 1

    report = report_of(db, session, second)
    assert report is not None
    assert report.outcome == Outcome.DONE
    assert report.fields["wake"] == "fired"
    early = report_of(db, session, first)
    assert early is not None
    assert early.fields["wake"] == "early"
    events = [r for r in session_rows(db, session) if r.role == "event"]
    assert len(events) == 2
    assert events[1].step_id == landing_of(db, session, second)
    assert open_watches(db, session) == []


async def test_a_cancelled_run_cancels_the_watch_and_queues_no_turn(
    app: FastAPI, db: Session
) -> None:
    session, _project, run, monitor = _armed(db)
    branch_id = monitor.branch_id
    _move(db, run.id, RunStatus.CANCELLED)

    await evaluate_monitors(MemorySessionLog())
    drain_jobs(kinds=("delivery",))

    db.refresh(monitor)
    assert monitor.state == MonitorState.CLEARED
    report = report_of(db, session, branch_id)
    assert report is not None
    assert report.outcome == Outcome.CANCELLED
    assert landing_of(db, session, branch_id) == current_step(db, session.id)
    assert open_watches(db, session) == []
    assert not [r for r in session_rows(db, session) if r.role == "event"]
    assert turn_jobs(db) == 0


async def test_a_watch_survives_a_handover_and_reports_on_the_new_step(
    app: FastAPI, db: Session
) -> None:
    session, _project, run, monitor = _armed(db)
    branch_id = monitor.branch_id
    graph = chat_graph()
    main_step = current_step(db, session.id)

    def hand_over(db_: Session) -> None:
        graph_session = chat_engine(db_, graph).open(str(session.id))
        fields = _held_handles(graph_session, graph, main_step, "study_scope")
        graph_session.take_next(main_step, "study_scope", fields, None)

    side_branch.write_transaction(db, hand_over)

    scope_step = current_step(db, session.id)
    assert scope_step != main_step
    assert chat_engine(db).open(str(session.id)).step(scope_step).node_id == (
        "study_scope"
    )
    assert open_watches(db, session) == [branch_id]
    assert landing_of(db, session, branch_id) == scope_step

    _move(db, run.id, RunStatus.COMPLETED, exit_code=0)
    await evaluate_monitors(MemorySessionLog())
    assert drain_jobs(kinds=("delivery",)) == 1

    event = _assert_delivered(db, session, branch_id, "fired")
    assert event.step_id == scope_step


async def test_the_fold_reports_the_wake_and_the_delivery_job_reports_nothing_twice(
    app: FastAPI, db: Session
) -> None:
    make_ready(db)
    session, _project, run, monitor = _armed(db)
    branch_id = monitor.branch_id
    _move(db, run.id, RunStatus.COMPLETED, exit_code=0)
    await evaluate_monitors(MemorySessionLog())

    opened = open_interactive(db, session, "hi")

    assert opened.monitors["notes"]
    report = report_of(db, session, branch_id)
    assert report is not None
    assert report.outcome == Outcome.DONE
    assert report.fields["wake"] == "fired"
    db.refresh(monitor)
    folded = db.get(AgentMessage, monitor.delivered_message_id)
    assert folded is not None
    assert folded.role == "user"
    assert folded.step_id == landing_of(db, session, branch_id)
    turns_before = turn_jobs(db)

    complete_open_rows(db, session)
    assert drain_jobs(kinds=("delivery",)) == 1

    assert not [r for r in session_rows(db, session) if r.role == "event"]
    assert report_of(db, session, branch_id) == report
    assert open_watches(db, session) == []
    assert turn_jobs(db) == turns_before


async def test_a_fired_watch_exports_its_arming_and_its_end(
    app: FastAPI, db: Session
) -> None:
    exporter = tracing()
    session, _project, run, monitor = _armed(db)
    branch_id = monitor.branch_id
    (armed,) = _watch_spans(exporter)
    _assert_armed(armed, session, branch_id)
    _move(db, run.id, RunStatus.COMPLETED, exit_code=0)

    await evaluate_monitors(MemorySessionLog())
    assert drain_jobs(kinds=("delivery",)) == 1

    _, ended = _watch_spans(exporter)
    _assert_ended(ended, armed, "done")
    assert "pypsa_app.report" not in ended
    assert "pypsa_app.report_note" not in ended


async def test_an_early_wake_exports_the_end_and_then_the_new_branch(
    app: FastAPI, db: Session
) -> None:
    exporter = tracing()
    session, _project, run, monitor = _armed(db)
    fail_job(db, run)

    await evaluate_monitors(MemorySessionLog())
    assert drain_jobs(kinds=("delivery",)) == 1

    armed, ended, again = _watch_spans(exporter)
    _assert_ended(ended, armed, "done")
    db.refresh(monitor)
    _assert_armed(again, session, monitor.branch_id)
    assert again["pypsa_app.step_id"] != armed["pypsa_app.step_id"]


async def test_a_cancelled_watch_exports_cancelled(app: FastAPI, db: Session) -> None:
    exporter = tracing()
    _session, _project, run, _monitor = _armed(db)
    _move(db, run.id, RunStatus.CANCELLED)

    await evaluate_monitors(MemorySessionLog())

    armed, ended = _watch_spans(exporter)
    _assert_ended(ended, armed, "cancelled")


def test_a_rolled_back_delivery_exports_nothing(app: FastAPI, db: Session) -> None:
    exporter = tracing()
    session, _project, _run, monitor = _armed(db)

    begin_write(db)
    watch.report_wake(db, session.id, monitor, "early", "a job failed")
    db.rollback()

    assert len(_watch_spans(exporter)) == 1
