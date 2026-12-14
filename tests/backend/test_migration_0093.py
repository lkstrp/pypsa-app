"""0093 stamps run monitors that delivered their study run's verdict."""

from datetime import datetime, timedelta

from alembic import command
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from pypsa_app.backend import migrations
from pypsa_app.backend.database import new_session
from pypsa_app.backend.migrations import run_migrations
from pypsa_app.backend.models import (
    AgentMessage,
    AgentMonitor,
    AgentSession,
    MonitorState,
    Project,
    RunStatus,
    utcnow,
)
from tests.support.agent_monitors import add_run, add_session, add_study_run, arm_run
from tests.support.study import study_for
from tests.support.users import add_project, add_user


def _fired(
    db: Session,
    session: AgentSession,
    project: Project,
    *,
    fired_at: datetime,
    verdict_at: datetime,
    delivered_at: datetime | None,
) -> AgentMonitor:
    run = add_run(
        db,
        project=project,
        status=RunStatus.COMPLETED,
        study_id=study_for(db, session).id,
    )
    add_study_run(db, session, run, verdict="pass", settled_at=verdict_at)
    monitor = arm_run(db, session, run)
    monitor.state = MonitorState.FIRED
    monitor.settled_at = fired_at
    if delivered_at is not None:
        message = AgentMessage(
            session_id=session.id, role="event", parts={}, created_at=delivered_at
        )
        db.add(message)
        db.flush()
        monitor.delivered_message_id = message.id
    db.commit()
    return monitor


def test_0093_stamps_only_monitors_that_delivered_the_current_verdict(
    db_engine: Engine,
) -> None:
    command.upgrade(migrations._config(), "0092")
    fired_at = utcnow().replace(microsecond=0)
    verdict_at = fired_at + timedelta(seconds=5)
    with new_session() as db:
        user = add_user(db)
        project = add_project(db, user)
        session = add_session(db, user, project)
        seen = _fired(
            db,
            session,
            project,
            fired_at=fired_at,
            verdict_at=verdict_at,
            delivered_at=verdict_at + timedelta(seconds=1),
        )
        before = _fired(
            db,
            session,
            project,
            fired_at=fired_at,
            verdict_at=verdict_at,
            delivered_at=fired_at + timedelta(seconds=1),
        )
        undelivered = _fired(
            db,
            session,
            project,
            fired_at=fired_at,
            verdict_at=verdict_at,
            delivered_at=None,
        )
        armed = arm_run(
            db,
            session,
            add_run(db, project=project, study_id=study_for(db, session).id),
        )
        ids = seen.id, before.id, undelivered.id, armed.id

    run_migrations()

    with new_session() as db:
        seen, before, undelivered, armed = (db.get(AgentMonitor, i) for i in ids)
        assert seen.settled_at == verdict_at
        assert before.settled_at == fired_at, "a pre-rewrite delivery is re-armed"
        assert undelivered.settled_at == fired_at, "an undelivered watch is left"
        assert armed.settled_at is None
