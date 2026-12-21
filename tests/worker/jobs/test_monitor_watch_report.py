"""A wake reports through its monitor's watch branch, clears and drops cancel it."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import update

from contextgraph import Outcome
from pypsa_app.backend.models import (
    AgentMonitor,
    AgentSession,
    MonitorKind,
    MonitorState,
    ProjectMember,
    ProjectRole,
    RunStatus,
)
from pypsa_app.backend.services.assistant import monitors as monitors_module
from pypsa_app.backend.services.assistant import resume as resume_module
from pypsa_app.backend.services.assistant import watch as watch_module
from pypsa_app.backend.services.assistant.graph import (
    MAIN,
    chat_engine,
    current_step,
)
from pypsa_app.backend.services.assistant.session_log import MemorySessionLog
from tests.support.agent import evaluate_monitors, open_interactive
from tests.support.agent_monitors import (
    add_run,
    add_session,
    arm_run,
    fail_job,
    landing_of,
    make_ready,
    open_watches,
    report_of,
)
from tests.support.jobs import drain_jobs
from tests.support.users import add_member, add_project, add_user

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy.orm import Session


def _failed_run_monitor(db: Session) -> tuple[AgentSession, AgentMonitor]:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.FAILED)
    return session, arm_run(db, session, run)


async def test_a_delivered_fired_wake_reports_through_its_branch(
    app: FastAPI, db: Session
) -> None:
    session, monitor = _failed_run_monitor(db)
    branch_id = monitor.branch_id
    assert branch_id is not None

    await evaluate_monitors(MemorySessionLog())
    assert drain_jobs(kinds=("delivery",)) == 1

    report = report_of(db, session, branch_id)
    assert report is not None
    assert report.outcome == Outcome.DONE
    assert report.fields["monitor_id"] == str(monitor.id)
    assert report.fields["wake"] == "fired"
    assert str(monitor.subject_id) in str(report.fields["note"])
    landed = landing_of(db, session, branch_id)
    assert landed == current_step(db, session.id)
    assert open_watches(db, session) == []


async def test_an_early_wake_reports_and_re_arms_a_fresh_branch(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.RUNNING, exit_code=None)
    monitor = arm_run(db, session, run)
    first = monitor.branch_id
    assert first is not None
    fail_job(db, run)

    await evaluate_monitors(MemorySessionLog())
    assert drain_jobs(kinds=("delivery",)) == 1

    report = report_of(db, session, first)
    assert report is not None
    assert report.fields["wake"] == "early"
    db.refresh(monitor)
    assert monitor.state == MonitorState.ARMED
    assert monitor.branch_id != first
    assert open_watches(db, session) == [monitor.branch_id]
    step = chat_engine(db).open(str(session.id)).branch(monitor.branch_id)
    assert step.spawning_step_id == current_step(db, session.id)


async def test_the_fold_reports_a_settled_wake_through_its_branch(
    app: FastAPI, db: Session
) -> None:
    make_ready(db)
    session, monitor = _failed_run_monitor(db)
    branch_id = monitor.branch_id
    assert branch_id is not None
    await evaluate_monitors(MemorySessionLog())

    opened = open_interactive(db, session, "hi")

    assert opened.monitors["notes"]
    report = report_of(db, session, branch_id)
    assert report is not None
    assert report.fields["wake"] == "fired"
    assert open_watches(db, session) == []


async def test_the_fold_reports_an_early_wake_and_re_arms(
    app: FastAPI, db: Session
) -> None:
    make_ready(db)
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.RUNNING, exit_code=None)
    monitor = arm_run(db, session, run)
    first = monitor.branch_id
    assert first is not None
    fail_job(db, run)
    await evaluate_monitors(MemorySessionLog())

    open_interactive(db, session, "hi")

    report = report_of(db, session, first)
    assert report is not None
    assert report.fields["wake"] == "early"
    db.refresh(monitor)
    assert open_watches(db, session) == [monitor.branch_id]
    assert monitor.branch_id != first


def test_a_wake_on_a_closed_branch_spawns_a_fresh_one(
    app: FastAPI, db: Session
) -> None:
    session, monitor = _failed_run_monitor(db)
    old = monitor.branch_id
    assert old is not None
    chat_engine(db).open(str(session.id)).cancel(old, by=None)
    db.commit()

    landed = watch_module.report_wake(db, session.id, monitor, "fired", "it fired")
    db.commit()

    assert monitor.branch_id != old
    report = report_of(db, session, monitor.branch_id)
    assert report is not None
    assert report.fields == {
        "monitor_id": str(monitor.id),
        "wake": "fired",
        "note": "it fired",
    }
    assert landed == current_step(db, session.id)


async def test_a_monitor_the_tick_clears_has_its_branch_cancelled(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    session = add_session(db, user, add_project(db, user))
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=uuid.uuid4(),
        name="gone",
        message="watching",
    )
    branch_id = monitor.branch_id
    assert branch_id is not None

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.CLEARED
    report = report_of(db, session, branch_id)
    assert report is not None
    assert report.outcome == Outcome.CANCELLED
    assert open_watches(db, session) == []


async def test_a_failing_cancel_leaves_the_clear_committed(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    session = add_session(db, user, add_project(db, user))
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=uuid.uuid4(),
        name="gone",
        message="watching",
    )

    # Pointing the row at main makes the engine refuse the cancel: main never ends.
    monitor.branch_id = MAIN
    db.commit()

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.CLEARED


async def test_dropping_a_revoked_owners_monitors_cancels_their_branches(
    app: FastAPI, db: Session
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    editor = add_user(db)
    add_member(db, project, editor, ProjectRole.EDITOR)
    session = add_session(db, editor, project)
    run = add_run(db, project=project, status=RunStatus.FAILED)
    monitor = arm_run(db, session, run)
    branch_id = monitor.branch_id
    assert branch_id is not None
    db.execute(
        update(ProjectMember)
        .where(
            ProjectMember.project_id == project.id, ProjectMember.user_id == editor.id
        )
        .values(role=ProjectRole.VIEWER)
    )
    db.commit()

    await evaluate_monitors(MemorySessionLog())
    assert drain_jobs(kinds=("delivery",)) == 1

    report = report_of(db, session, branch_id)
    assert report is not None
    assert report.outcome == Outcome.CANCELLED
    assert open_watches(db, session) == []


__all__ = ["resume_module"]
