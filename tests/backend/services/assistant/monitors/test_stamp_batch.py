"""The settled stamp on a large pending backlog."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import TYPE_CHECKING

from pypsa_app.backend.models import AgentMonitor, MonitorKind, MonitorState
from pypsa_app.backend.models.base import utcnow
from pypsa_app.backend.services.assistant import resume as resume_module
from tests.support.agent_monitors import add_session
from tests.support.users import add_project, add_user

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def test_the_settled_stamp_takes_a_thousand_pending_wakes(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    base = utcnow()
    rows = [
        AgentMonitor(
            id=uuid.uuid4(),
            session_id=session.id,
            subject_id=uuid.uuid4(),
            kind=MonitorKind.RUN,
            name="w",
            message="watching",
            state=MonitorState.FIRED,
            outcome={"status": "FAILED"},
            settled_at=base + timedelta(seconds=i),
        )
        for i in range(1000)
    ]
    db.add_all(rows)
    db.commit()
    won = resume_module._stamp(db, rows, uuid.uuid4(), early=False)
    assert len(won) == 1000
