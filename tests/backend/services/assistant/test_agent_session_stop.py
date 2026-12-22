"""Cancelling or deleting a session stops its open turn's job.

Runs over `engine_db`, so the job `UPDATE ... RETURNING` and the cascade are the
database's own.
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select

from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    Job,
    MessageStatus,
)
from pypsa_app.backend.models.base import utcnow
from pypsa_app.backend.services.assistant import session as session_service
from tests.support.agent_monitors import add_session
from tests.support.users import add_project, add_user, admin_user

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session


@pytest.fixture
def session(engine_db: Session) -> AgentSession:
    """An empty session of a fresh user, in a project they own."""
    user = add_user(engine_db)
    return add_session(engine_db, user, add_project(engine_db, user))


def _turn(
    db: Session,
    session: AgentSession,
    status: MessageStatus,
    *,
    job: bool = True,
    held: bool = False,
) -> tuple[uuid.UUID, uuid.UUID | None]:
    """An assistant message in ``status``, optionally with a turn job, committed."""
    message = AgentMessage(session_id=session.id, role="assistant", status=status)
    db.add(message)
    db.flush()
    job_id = None
    if job:
        row = queue.enqueue(db, "turn", message.id, group_key=None)
        if held:
            row.claimed_by = uuid.uuid4()
            row.lease_until = utcnow() + dt.timedelta(hours=1)
        db.flush()
        job_id = row.id
    db.commit()
    return message.id, job_id


def _job(db: Session, job_id: uuid.UUID) -> Job:
    db.expire_all()
    job = db.get(Job, job_id)
    assert job is not None
    return job


def _status(db: Session, message_id: uuid.UUID) -> MessageStatus | None:
    db.expire_all()
    return db.scalar(select(AgentMessage.status).where(AgentMessage.id == message_id))


def test_cancel_closes_an_unheld_job_and_settles_the_message(
    engine_db: Session, session: AgentSession
) -> None:
    db = engine_db
    message_id, job_id = _turn(db, session, MessageStatus.QUEUED)

    response, settled = session_service.request_cancel(db, session)

    assert response.cancelled is True
    assert settled == [message_id]
    assert _status(db, message_id) == MessageStatus.CANCELLED
    assert _job(db, job_id).done_at is not None


def test_cancel_flags_a_held_job_and_leaves_it_to_the_worker(
    engine_db: Session, session: AgentSession
) -> None:
    db = engine_db
    message_id, job_id = _turn(db, session, MessageStatus.STREAMING, held=True)

    response, settled = session_service.request_cancel(db, session)

    assert response.cancelled is True
    assert settled == []
    job = _job(db, job_id)
    assert job.cancel_requested is True
    assert job.done_at is None
    assert _status(db, message_id) == MessageStatus.STREAMING


def test_cancel_without_an_open_turn_cancels_nothing(
    engine_db: Session, session: AgentSession
) -> None:
    db = engine_db
    _turn(db, session, MessageStatus.COMPLETE, job=False)

    response, settled = session_service.request_cancel(db, session)

    assert response.cancelled is False
    assert settled == []


def test_delete_without_an_open_turn_removes_the_session_and_its_messages(
    engine_db: Session, session: AgentSession
) -> None:
    db = engine_db
    session_id = session.id
    message_id, job_id = _turn(db, session, MessageStatus.COMPLETE)
    queue.mark_done(db, "turn", message_id)
    db.commit()

    session_service.delete_agent_session(session, db)

    db.expire_all()
    assert db.get(AgentSession, session_id) is None
    assert _status(db, message_id) is None
    assert _job(db, job_id).cancel_requested is False


def _delete(db: Session, session: AgentSession) -> None:
    session_service.delete_agent_session(session, db)


def _admin_delete(db: Session, session: AgentSession) -> None:
    session_service.admin_delete_session(db, admin_user(db), session)


@pytest.mark.parametrize("delete", [_delete, _admin_delete])
def test_delete_flags_a_held_turn_job(
    engine_db: Session, session: AgentSession, delete: Callable[..., None]
) -> None:
    db = engine_db
    session_id = session.id
    _, job_id = _turn(db, session, MessageStatus.STREAMING, held=True)

    delete(db, session)

    job = _job(db, job_id)
    assert job.cancel_requested is True
    assert job.done_at is None
    assert db.get(AgentSession, session_id) is None


def test_delete_closes_an_unheld_turn_job(
    engine_db: Session, session: AgentSession
) -> None:
    db = engine_db
    _, job_id = _turn(db, session, MessageStatus.QUEUED)

    session_service.delete_agent_session(session, db)

    assert _job(db, job_id).done_at is not None
