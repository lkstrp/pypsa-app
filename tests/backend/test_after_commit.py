"""Tests of `database.after_commit`, for work that needs a durable transaction."""

import logging
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from pypsa_app.backend.database import after_commit, new_session
from tests.support.settings import settings_override


class _Base(DeclarativeBase):
    pass


class _Row(_Base):
    __tablename__ = "after_commit_rows"

    id: Mapped[int] = mapped_column(primary_key=True)


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Session]:
    settings_override(app={"data_dir": str(tmp_path)})
    with new_session() as session:
        session.execute(text("SELECT 1"))
        yield session


def test_the_callback_runs_on_commit_and_only_once(db: Session) -> None:
    ran: list[str] = []
    after_commit(db, lambda: ran.append("a"))
    assert ran == []
    db.commit()
    db.execute(text("SELECT 1"))
    db.commit()
    assert ran == ["a"]


def test_a_rollback_drops_the_callback(db: Session) -> None:
    ran: list[str] = []
    after_commit(db, lambda: ran.append("a"))
    db.rollback()
    db.execute(text("SELECT 1"))
    db.commit()
    assert ran == []


def test_a_raising_callback_fails_neither_the_commit_nor_its_neighbour(
    db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    ran: list[str] = []

    def _boom() -> None:
        raise ValueError("boom")

    after_commit(db, _boom)
    after_commit(db, lambda: ran.append("b"))
    with caplog.at_level(logging.WARNING):
        db.commit()
    assert ran == ["b"]
    assert any(r.levelno == logging.WARNING and r.exc_info for r in caplog.records)


def test_a_released_savepoint_is_not_yet_a_commit(db: Session) -> None:
    ran: list[str] = []
    after_commit(db, lambda: ran.append("a"))
    with db.begin_nested():
        db.execute(text("SELECT 1"))
    assert ran == []
    db.commit()
    assert ran == ["a"]


def test_a_savepoint_rollback_drops_only_what_it_registered(db: Session) -> None:
    ran: list[str] = []
    after_commit(db, lambda: ran.append("outer"))
    savepoint = db.begin_nested()
    after_commit(db, lambda: ran.append("inner"))
    savepoint.rollback()
    db.commit()
    assert ran == ["outer"]


def _fail_a_flush(db: Session) -> None:
    db.add(_Row(id=None))
    db.flush()
    db.expunge_all()
    db.add(_Row(id=1))
    db.flush()


def test_a_failed_flush_in_a_savepoint_keeps_the_outer_callback(db: Session) -> None:
    _Base.metadata.create_all(db.connection())
    ran: list[str] = []
    after_commit(db, lambda: ran.append("outer"))

    def _in_a_savepoint() -> None:
        with db.begin_nested():
            after_commit(db, lambda: ran.append("inner"))
            _fail_a_flush(db)

    with pytest.raises(IntegrityError):
        _in_a_savepoint()
    db.commit()
    assert ran == ["outer"]


def test_a_failed_flush_then_rollback_drops_the_callback(db: Session) -> None:
    _Base.metadata.create_all(db.connection())
    ran: list[str] = []
    after_commit(db, lambda: ran.append("a"))
    with pytest.raises(IntegrityError):
        _fail_a_flush(db)
    db.rollback()
    db.execute(text("SELECT 1"))
    db.commit()
    assert ran == []
