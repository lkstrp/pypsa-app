"""Arming a monitor spawns its watch branch on the session's main step."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from contextgraph import WaitFor
from pypsa_app.backend.models import AgentMonitor, AgentSession, MonitorKind
from pypsa_app.backend.services.assistant import monitors as monitors_module
from pypsa_app.backend.services.assistant.graph import MAIN, chat_engine
from tests.support.agent_monitors import add_session, open_watches
from tests.support.users import add_project, add_user

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def _arm(db: Session, session: AgentSession, subject_id: uuid.UUID) -> AgentMonitor:
    return monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=subject_id,
        name="baseline",
        message="watching the run",
    )


def test_arming_opens_one_pending_watch_call_on_the_main_step(db: Session) -> None:
    session = add_session(db, add_user(db), add_project(db, add_user(db)))
    main_step = chat_engine(db).open(str(session.id)).branch(MAIN).step_ids[-1]

    monitor = _arm(db, session, uuid.uuid4())

    graph_session = chat_engine(db).open(str(session.id))
    assert monitor.branch_id is not None
    assert open_watches(db, session) == [monitor.branch_id]
    branch = graph_session.branch(monitor.branch_id)
    assert branch.spawning_step_id == main_step
    assert branch.holder_id == main_step
    assert not branch.blocking
    job = graph_session.step(branch.step_ids[0])
    assert job.received.fields == {"monitor_id": str(monitor.id)}
    assert job.wait == WaitFor.EVENT


def test_arming_the_same_run_again_opens_no_second_watch(db: Session) -> None:
    session = add_session(db, add_user(db), add_project(db, add_user(db)))
    subject_id = uuid.uuid4()

    first = _arm(db, session, subject_id)
    second = _arm(db, session, subject_id)

    assert second.id == first.id
    assert second.branch_id == first.branch_id
    assert open_watches(db, session) == [first.branch_id]


def test_a_monitor_armed_from_a_side_branch_step_lands_on_main(db: Session) -> None:
    session = add_session(db, add_user(db), add_project(db, add_user(db)))
    graph_session = chat_engine(db).open(str(session.id))
    main_step = graph_session.branch(MAIN).step_ids[-1]
    side = graph_session.spawn(main_step, "diagnosis", {"run_id": str(uuid.uuid4())})
    db.commit()

    monitor = _arm(db, session, uuid.uuid4())

    graph_session = chat_engine(db).open(str(session.id))
    assert monitor.branch_id is not None
    branch = graph_session.branch(monitor.branch_id)
    assert branch.parent_id == MAIN
    assert branch.spawning_step_id == main_step
    assert graph_session.branch(side).step_ids
    assert open_watches(db, session) == [monitor.branch_id]
