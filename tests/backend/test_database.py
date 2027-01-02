"""The database module: health probe, the DB clock, SKIP LOCKED, advisory locks and
the SQLite write lock."""

import sqlite3
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from pypsa_app.backend import database
from pypsa_app.backend.database import (
    HISTORY_NAMESPACE,
    STORE_JOIN_NAMESPACE,
    WORKDIR_NAMESPACE,
    DatabaseProbe,
    OwnerLock,
    SweepLock,
    begin_write,
    check_database,
    db_now,
    for_update_skip_locked,
    new_session,
    savepoint,
    str_position,
    try_advisory_xact_lock,
    try_session_lock,
    upsert,
)
from pypsa_app.backend.models import Instance, ProjectMember, ProjectRole, utcnow
from tests.support.settings import settings_override


@pytest.fixture
def _isolated_database(tmp_path: Path) -> None:
    settings_override(app={"data_dir": str(tmp_path)})


@pytest.mark.usefixtures("_isolated_database")
def test_check_database_is_healthy_against_sqlite() -> None:
    assert check_database() == {"status": "healthy", "detail": ""}


@pytest.mark.usefixtures("_isolated_database")
async def test_database_probe_answers_a_fixed_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _raise_new_session() -> Any:
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    monkeypatch.setattr(database, "new_session", _raise_new_session)

    check = await DatabaseProbe().check()

    assert DatabaseProbe.name == "database"
    assert check == {"status": "unhealthy", "detail": "database unreachable"}


@pytest.mark.usefixtures("_isolated_database")
def test_a_member_of_a_missing_project_is_rejected() -> None:
    """Foreign keys are enforced on SQLite connections."""
    from pypsa_app.backend.models import Base

    Base.metadata.create_all(database.get_engine())
    with new_session() as db:
        db.add(
            ProjectMember(
                project_id=uuid.uuid4(), user_id=uuid.uuid4(), role=ProjectRole.OWNER
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()


N = 6


def _seed(db) -> set[uuid.UUID]:
    """Instances double as claimable rows."""
    ids = {uuid.uuid4() for _ in range(N)}
    for i in ids:
        db.add(
            Instance(
                id=i,
                started_at=db.scalar(select(db_now())),
                heartbeat_at=db.scalar(select(db_now())),
                hostname="h",
                pid=1,
            )
        )
    db.commit()
    return ids


def test_db_now_offset(engine_db) -> None:
    base = engine_db.scalar(select(db_now()))
    later = engine_db.scalar(select(db_now(timedelta(seconds=60))))
    assert timedelta(seconds=55) < later - base < timedelta(seconds=65)


@pytest.mark.parametrize(
    ("text_", "needle", "position"),
    [
        ("a/b/c", "/", 2),
        ("abc", "/", 0),
        ("\u00e9%_/x", "/", 4),
        ("a/.b", "/.", 2),
        ("A", "a", 0),
    ],
    ids=["first", "absent", "non-ascii", "two-chars", "case"],
)
def test_str_position_is_one_based_and_zero_when_absent(
    engine_db, text_: str, needle: str, position: int
) -> None:
    assert engine_db.scalar(select(str_position(text_, needle))) == position


def test_for_update_skip_locked_skips_rows_locked_by_another_session(engine_db) -> None:
    if engine_db.get_bind().dialect.name != "postgresql":
        pytest.skip("SKIP LOCKED needs postgres")
    ids = _seed(engine_db)
    stmt = select(Instance.id).where(Instance.id.in_(ids))
    with new_session() as a, new_session() as b:
        locked = set(a.scalars(for_update_skip_locked(stmt).limit(1)))
        assert len(locked) == 1
        seen = set(b.scalars(for_update_skip_locked(stmt)))
        assert seen == ids - locked


def test_a_second_upsert_on_the_same_key_updates_the_row(engine_db) -> None:
    key = uuid.uuid4()
    for hostname in ("first", "second"):
        statement = upsert(engine_db, Instance).values(
            id=key,
            started_at=db_now(),
            heartbeat_at=db_now(),
            hostname=hostname,
            pid=1,
        )
        engine_db.execute(
            statement.on_conflict_do_update(
                index_elements=["id"], set_={"hostname": statement.excluded.hostname}
            )
        )
        engine_db.commit()
    stored = engine_db.scalars(select(Instance.hostname).where(Instance.id == key))
    assert stored.all() == ["second"]


def test_advisory_lock_excludes_until_commit(engine_db) -> None:
    if engine_db.get_bind().dialect.name != "postgresql":
        with new_session() as a:
            assert try_advisory_xact_lock(a, SweepLock.REAPER)
        return
    with new_session() as a, new_session() as b:
        assert try_advisory_xact_lock(a, SweepLock.REAPER)
        assert not try_advisory_xact_lock(b, SweepLock.REAPER)
        a.commit()
        assert try_advisory_xact_lock(b, SweepLock.REAPER)
        b.commit()


def test_a_project_lock_excludes_only_the_same_project(engine_db) -> None:
    one = OwnerLock(STORE_JOIN_NAMESPACE, uuid.UUID(int=1 << 96))
    other = OwnerLock(STORE_JOIN_NAMESPACE, uuid.UUID(int=2 << 96))
    contended = engine_db.get_bind().dialect.name == "postgresql"
    with new_session() as a, new_session() as b:
        assert try_advisory_xact_lock(a, one)
        assert try_advisory_xact_lock(b, one) is not contended
        assert try_advisory_xact_lock(b, other)
        a.commit()
        assert try_advisory_xact_lock(b, one)


@pytest.mark.usefixtures("engine_db")
def test_a_session_lock_excludes_only_the_same_key(tmp_path: Path) -> None:
    lock_dir = tmp_path / "missing" / "locks"
    key = OwnerLock(WORKDIR_NAMESPACE, uuid.UUID(int=1 << 96))
    other_project = OwnerLock(WORKDIR_NAMESPACE, uuid.UUID(int=2 << 96))
    other_namespace = OwnerLock(HISTORY_NAMESPACE, key.owner_id)
    with try_session_lock(key, lock_dir) as held:
        assert held
        # A refused try must not free the lock of its holder.
        for _ in range(2):
            with try_session_lock(key, lock_dir) as again:
                assert not again
        for free in (other_project, other_namespace):
            with try_session_lock(free, lock_dir) as taken:
                assert taken


@pytest.mark.usefixtures("engine_db")
def test_a_session_lock_is_free_after_its_body_raises(tmp_path: Path) -> None:
    key = OwnerLock(WORKDIR_NAMESPACE, uuid.UUID(int=1 << 96))
    with pytest.raises(ValueError, match="mine"), try_session_lock(key, tmp_path):
        raise ValueError("mine")
    with try_session_lock(key, tmp_path) as held:
        assert held


def test_begin_write_keeps_a_read_then_write_transaction_from_a_racing_writer(
    engine_db,
) -> None:
    if engine_db.get_bind().dialect.name != "sqlite":
        pytest.skip("only SQLite takes the write lock itself")
    engine_db.execute(text("CREATE TABLE scratch (v INTEGER)"))
    engine_db.commit()
    path = engine_db.get_bind().url.database
    with new_session() as db, sqlite3.connect(path, timeout=0) as other:
        begin_write(db)
        # A savepoint that only reads, as the turn sink's publish request does.
        with db.begin_nested():
            db.execute(text("SELECT count(*) FROM scratch")).scalar_one()
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            other.execute("INSERT INTO scratch VALUES (2)")
        db.execute(text("INSERT INTO scratch VALUES (1)"))
        db.commit()
    assert engine_db.execute(text("SELECT v FROM scratch")).scalars().all() == [1]


def test_begin_write_refuses_a_session_with_a_transaction_begun(engine_db) -> None:
    if engine_db.get_bind().dialect.name != "sqlite":
        pytest.skip("only SQLite takes the write lock itself")
    engine_db.execute(select(1))
    with pytest.raises(RuntimeError, match="no transaction begun"):
        begin_write(engine_db)
    engine_db.rollback()


def _instance() -> Instance:
    now = utcnow()
    return Instance(
        id=uuid.uuid4(), started_at=now, heartbeat_at=now, hostname="h", pid=1
    )


@pytest.mark.parametrize("read_first", [False, True], ids=["first", "after-a-read"])
@pytest.mark.parametrize("commit", [False, True], ids=["rollback", "commit"])
def test_a_savepoint_follows_its_callers_transaction(
    engine_db, *, read_first: bool, commit: bool
) -> None:
    row = _instance()
    key = row.id
    with new_session() as db:
        if read_first:
            db.execute(select(Instance.id)).all()
        with savepoint(db):
            db.add(row)
        if commit:
            db.commit()
        else:
            db.rollback()
    assert (engine_db.get(Instance, key) is not None) is commit


def test_an_error_in_a_savepoint_keeps_the_callers_earlier_write(engine_db) -> None:
    kept, dropped = _instance(), _instance()
    kept_id, dropped_id = kept.id, dropped.id

    def fail(db: Session) -> None:
        db.add(dropped)
        db.flush()
        raise ValueError("mine")

    with new_session() as db:
        db.add(kept)
        db.flush()
        with pytest.raises(ValueError, match="mine"), savepoint(db):
            fail(db)
        db.commit()
    assert engine_db.get(Instance, kept_id) is not None
    assert engine_db.get(Instance, dropped_id) is None


def test_a_savepoint_that_only_read_keeps_the_write_lock(engine_db) -> None:
    if engine_db.get_bind().dialect.name != "sqlite":
        pytest.skip("only SQLite takes the write lock itself")
    row = _instance()
    key = row.id
    path = engine_db.get_bind().url.database
    with new_session() as db, sqlite3.connect(path, timeout=0) as other:
        with savepoint(db):
            db.execute(select(Instance.id)).all()
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            other.execute("BEGIN IMMEDIATE")
        db.add(row)
        db.commit()
    assert engine_db.get(Instance, key) is not None


def test_db_engine_is_the_process_engine(db_engine) -> None:
    from pypsa_app.backend.database import get_engine, new_session

    with new_session() as session:
        assert session.get_bind() is db_engine
    assert get_engine() is db_engine
