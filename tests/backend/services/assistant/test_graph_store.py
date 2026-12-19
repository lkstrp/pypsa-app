"""The database stores of the context graph, over both database legs."""

from __future__ import annotations

import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from contextgraph import SessionState
from pypsa_app.backend.database import begin_write, new_session
from pypsa_app.backend.models import AgentMessage, AgentSession
from pypsa_app.backend.services.assistant.graph import (
    CHAT,
    chat_engine,
    current_step,
    start_document,
)
from pypsa_app.backend.services.assistant.graph_store import (
    DbSessionStore,
    MessageThreads,
)
from pypsa_app.backend.services.assistant.history import build_history
from tests.contextgraph.store_contract import SessionStoreContract, ThreadStoreContract
from tests.support.agent_monitors import add_session
from tests.support.users import add_project, add_user

if TYPE_CHECKING:
    from collections.abc import Callable

    from pydantic import JsonValue
    from sqlalchemy.orm import Session


def _documentless_session(db: Session) -> AgentSession:
    """A session row whose document the test starts itself."""
    owner = add_user(db)
    session = add_session(db, owner, add_project(db, owner))
    session.graph_state = None
    db.commit()
    return session


def _row(db: Session, session: AgentSession, step_id: str, **fields) -> AgentMessage:
    fields.setdefault("parts", {})
    row = AgentMessage(session_id=session.id, step_id=step_id, role="user", **fields)
    db.add(row)
    db.flush()
    return row


class TestDbSessionStore(SessionStoreContract):
    @pytest.fixture
    def sid(self, db: Session) -> str:
        return str(_documentless_session(db).id)

    @pytest.fixture
    def store(self, db: Session, sid: str) -> DbSessionStore:
        return DbSessionStore(db)

    def test_load_of_a_row_without_a_document_raises(
        self, db: Session, store: DbSessionStore, sid: str
    ) -> None:
        with pytest.raises(KeyError):
            store.load(sid)

    def test_create_for_a_missing_row_raises(self, db: Session) -> None:
        state = SessionState(session_id=str(uuid.uuid4()), branches={}, steps={})
        with pytest.raises(KeyError):
            DbSessionStore(db).create(state)


class TestMessageThreads(ThreadStoreContract):
    @pytest.fixture
    def session(self, db: Session) -> AgentSession:
        return _documentless_session(db)

    @pytest.fixture
    def threads(self, db: Session) -> MessageThreads:
        return MessageThreads(db)

    @pytest.fixture
    def seeded_step(self, session: AgentSession) -> tuple[str, str]:
        return (str(session.id), "s1")

    @pytest.fixture
    def entry_for(
        self, db: Session, session: AgentSession
    ) -> Callable[[JsonValue], tuple[JsonValue, JsonValue]]:
        made = 0

        def make(_value: JsonValue) -> tuple[JsonValue, JsonValue]:
            nonlocal made
            made += 1
            created = datetime(2030, 1, 1, tzinfo=UTC) + timedelta(seconds=made)
            row = _row(db, session, "s0", created_at=created)
            return {"message_id": str(row.id)}, str(row.id)

        return make

    def test_append_of_a_row_outside_the_session_raises(
        self, db: Session, session: AgentSession
    ) -> None:
        other = _documentless_session(db)
        foreign = _row(db, other, "s0")
        with pytest.raises(KeyError):
            MessageThreads(db).append(
                str(session.id), "s1", {"message_id": str(foreign.id)}
            )
        assert foreign.step_id == "s0"
        with pytest.raises(KeyError):
            MessageThreads(db).append(str(session.id), "s1", {"message_id": "nope"})

    def test_superseded_rows_are_not_in_the_thread(
        self, db: Session, session: AgentSession
    ) -> None:
        kept = _row(db, session, "s1")
        _row(db, session, "s1", active=False)
        threads = MessageThreads(db)
        assert threads.thread(str(session.id), "s1") == (str(kept.id),)
        assert threads.rows(str(session.id), "s1") == [kept]


def test_history_ignores_rows_of_another_step(db: Session) -> None:
    session = _documentless_session(db)
    text = {"version": 1, "parts": [{"type": "text", "text": "x"}]}
    base = datetime(2030, 1, 1, tzinfo=UTC)
    _row(db, session, "s1", parts=text, created_at=base)
    elsewhere = {"version": 1, "parts": [{"type": "text", "text": "elsewhere"}]}
    _row(db, session, "s2", parts=elsewhere, created_at=base + timedelta(seconds=1))
    _row(db, session, "s1", parts=text, created_at=base + timedelta(seconds=2))
    rows = MessageThreads(db).rows(str(session.id), "s1")
    history = build_history(rows)
    assert [entry["content"] for entry in history] == ["x"]


def test_a_started_document_is_one_chat_step(db: Session) -> None:
    session = _documentless_session(db)
    assert start_document(db, session.id) == "s1"
    state = DbSessionStore(db).load(str(session.id))
    assert set(state.branches) == {"main"}
    assert {s.id: s.node_id for s in state.steps.values()} == {"s1": CHAT}
    assert current_step(db, session.id) == "s1"
    with pytest.raises(ValueError, match="already exists"):
        start_document(db, session.id)


def test_two_writers_lose_no_update(db: Session) -> None:
    session = _documentless_session(db)
    start_document(db, session.id)
    db.commit()
    sid = str(session.id)
    errors: list[BaseException] = []

    def bump(state: SessionState) -> tuple[SessionState, None]:
        return state.model_copy(
            update={"branch_counter": state.branch_counter + 1}
        ), None

    def work() -> None:
        try:
            with new_session() as writer:
                for _ in range(20):
                    begin_write(writer)
                    DbSessionStore(writer).update(sid, bump)
                    writer.commit()
        except BaseException as exc:  # noqa: BLE001 - surfaced in the main thread
            errors.append(exc)

    workers = [threading.Thread(target=work) for _ in range(2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    assert not errors
    db.expire_all()
    assert DbSessionStore(db).load(sid).branch_counter == 40


def test_the_row_lock_holds_until_the_caller_commits(db: Session) -> None:
    if db.get_bind().dialect.name != "postgresql":
        pytest.skip("only Postgres locks the row")
    session = _documentless_session(db)
    start_document(db, session.id)
    db.commit()
    chat_engine(db).open(str(session.id))
    DbSessionStore(db).update(str(session.id), lambda state: (state, None))
    with new_session() as other:
        locked = (
            select(AgentSession.id)
            .where(AgentSession.id == session.id)
            .with_for_update(nowait=True)
        )
        with pytest.raises(OperationalError):
            other.scalars(locked).all()
    db.commit()
    with new_session() as other:
        assert other.scalars(locked).all() == [session.id]
