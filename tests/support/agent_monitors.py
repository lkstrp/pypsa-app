"""Row builders and readers shared by the monitor test files."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import TYPE_CHECKING

from sqlalchemy import func, select

from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import (
    AgentMessage,
    AgentMonitor,
    AgentSession,
    Job,
    Run,
    RunJob,
    RunJobCauseClass,
    RunJobStatus,
    RunStatus,
    StudyRun,
    utcnow,
)
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.assistant.graph import chat_engine
from pypsa_app.backend.services.assistant.monitors import arm_monitor
from tests.support.agent_llm import seed_agent_models

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, User


def add_session(db: Session, user: User, project: Project) -> AgentSession:
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    return session


def add_run(
    db: Session,
    *,
    project: Project,
    run_id: uuid.UUID | None = None,
    status: RunStatus = RunStatus.COMPLETED,
    exit_code: int | None = 0,
    study_id: uuid.UUID | None = None,
    configfile: str | None = None,
    workflow: str = "pypsa-eur",
    user_id: uuid.UUID | None = None,
    started_at: datetime | None = None,
    completed_at: datetime | None = None,
) -> Run:
    run = Run(
        id=run_id or uuid.uuid4(),
        project_id=project.id,
        workflow=workflow,
        status=status,
        exit_code=exit_code,
        study_id=study_id,
        configfile=configfile,
        user_id=user_id,
        started_at=started_at,
        completed_at=completed_at,
    )
    db.add(run)
    db.commit()
    return run


def add_study_run(
    db: Session,
    session: AgentSession,
    run: Run,
    *,
    verdict: str | None = None,
    cause: RunJobCauseClass | None = None,
    verify: list[dict[str, str]] | None = None,
    settled_at: datetime | None = None,
) -> StudyRun:
    """The `StudyRun` row of `run`, settled when `verdict` is given."""
    row = StudyRun(
        run_id=run.id,
        study_id=run.study_id,
        bundle={},
        verify=verify or [],
        submitted_at=utcnow(),
        verdict=verdict,
        cause=cause,
        settled_at=settled_at or (utcnow() if verdict is not None else None),
    )
    db.add(row)
    db.commit()
    return row


def arm_run(db: Session, session: AgentSession, run: Run) -> AgentMonitor:
    """Arm a run monitor on ``session`` over ``run``."""
    return arm_monitor(
        db,
        session=session,
        subject_id=run.id,
        name=run.workflow,
        message="watching",
    )


def fail_job(db: Session, run: Run, job_id: int = 2) -> None:
    """Record a FAILED job of ``run``, the early wake's trigger."""
    db.add(
        RunJob(
            run_id=run.id,
            snakemake_job_id=job_id,
            rule="write_output",
            status=RunJobStatus.FAILED,
            error_message="Error in rule write_output:",
        )
    )
    db.commit()


def add_job(
    db: Session,
    run: Run,
    *outputs: str,
    status: RunJobStatus = RunJobStatus.COMPLETED,
) -> None:
    """Record a job of ``run`` that wrote ``outputs``."""
    db.add(
        RunJob(
            run_id=run.id,
            snakemake_job_id=1,
            rule="solve",
            status=status,
            outputs=list(outputs),
        )
    )
    db.commit()


def finish_writing(db: Session, run: Run, *outputs: str) -> None:
    """Complete ``run`` with a job that wrote ``outputs``.

    Its time span takes in the files a test writes before or after this call.
    """
    now = utcnow()
    run.started_at = now - timedelta(minutes=10)
    run.completed_at = now + timedelta(minutes=10)
    run.status = RunStatus.COMPLETED
    add_job(db, run, *outputs)


def make_ready(db: Session) -> None:
    """A usable model config, the precondition `open_interactive_turn` checks."""
    runtime_settings.write(db, {"agent.llm_api_key": "sk-test"}, actor="test")
    seed_agent_models(db, "m1")


def session_rows(db: Session, session: AgentSession) -> list[AgentMessage]:
    db.expire_all()
    return list(
        db.scalars(
            select(AgentMessage)
            .where(AgentMessage.session_id == session.id)
            .order_by(AgentMessage.created_at, AgentMessage.id)
        )
    )


def complete_open_rows(db: Session, session: AgentSession) -> None:
    """Finish the session's queued reply and close its turn job, so the next
    wake job can open."""
    for row in session_rows(db, session):
        if row.status == "queued":
            row.status = "complete"
            queue.mark_done(db, "turn", row.id)
    db.commit()


def open_watches(db: Session, session: AgentSession) -> list[str]:
    """The ids of the session's open watch branches."""
    db.expire_all()
    graph_session = chat_engine(db).open(str(session.id))
    return [
        b.id
        for b in graph_session.state.branches.values()
        if b.report is None and graph_session.step(b.step_ids[0]).node_id == "watch"
    ]


def report_of(db: Session, session: AgentSession, branch_id: str):
    """The branch's report, None while it is open."""
    db.expire_all()
    return chat_engine(db).open(str(session.id)).branch(branch_id).report


def landing_of(db: Session, session: AgentSession, branch_id: str) -> str:
    """The step the branch's report landed on."""
    return chat_engine(db).open(str(session.id)).branch(branch_id).holder_id


def turn_jobs(db: Session) -> int:
    """The number of turn jobs queued so far."""
    return db.scalar(select(func.count()).select_from(Job).where(Job.kind == "turn"))
