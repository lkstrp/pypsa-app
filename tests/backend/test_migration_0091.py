"""0091 stamps fired run monitors with their study run's verdict time."""

from datetime import timedelta

from alembic import command
from sqlalchemy import Engine

from pypsa_app.backend import migrations
from pypsa_app.backend.database import new_session
from pypsa_app.backend.migrations import run_migrations
from pypsa_app.backend.models import AgentMonitor, MonitorState, RunStatus, utcnow
from tests.support.agent_monitors import add_run, add_session, add_study_run, arm_run
from tests.support.study import study_for
from tests.support.users import add_project, add_user


def test_0091_marks_fired_run_monitors_as_seeing_the_current_verdict(
    db_engine: Engine,
) -> None:
    command.upgrade(migrations._config(), "0090")
    fired_at = utcnow().replace(microsecond=0)
    verdict_at = fired_at + timedelta(seconds=5)
    with new_session() as db:
        user = add_user(db)
        project = add_project(db, user)
        session = add_session(db, user, project)
        study_id = study_for(db, session).id
        run = add_run(
            db, project=project, status=RunStatus.COMPLETED, study_id=study_id
        )
        row = add_study_run(db, session, run, verdict="pass")
        row.settled_at = verdict_at
        fired = arm_run(db, session, run)
        fired.state = MonitorState.FIRED
        fired.settled_at = fired_at
        db.commit()
        armed = arm_run(db, session, run)
        fired_id, armed_id = fired.id, armed.id

    run_migrations()

    with new_session() as db:
        assert db.get(AgentMonitor, fired_id).settled_at == verdict_at
        assert db.get(AgentMonitor, armed_id).settled_at is None
