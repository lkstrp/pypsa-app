"""The engine, sessions, and the primitives that differ by dialect.

The engine and session factory are built on first use, so the URL can be set first.

Leases, heartbeats and due times that other processes compare are written with
``db_now``. Created, updated and last-login times come from ``models.base.utcnow``. Both
are naive UTC. A cutoff comes from the clock that stamped the column it is compared
with.
"""

import asyncio
import contextlib
import enum
import fcntl
import logging
import uuid
from collections.abc import Callable, Generator
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import (
    DateTime,
    Engine,
    Integer,
    Select,
    create_engine,
    event,
    text,
)
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, SessionTransaction, sessionmaker
from sqlalchemy.sql.compiler import SQLCompiler
from sqlalchemy.sql.expression import FunctionElement
from sqlalchemy.sql.type_api import TypeEngine
from sqlalchemy.sql.visitors import InternalTraversal

from pypsa_app.backend.jobs import nudge
from pypsa_app.backend.observability.health import Check, healthy, unhealthy
from pypsa_app.backend.process_state import Holder
from pypsa_app.backend.settings import (
    DB_MAX_OVERFLOW,
    DB_POOL_RECYCLE,
    DB_POOL_SIZE,
    DB_POOL_TIMEOUT,
    settings,
)

logger = logging.getLogger(__name__)

_AFTER_COMMIT_KEY = "database.after_commit"


def _enable_sqlite_foreign_keys(dbapi_connection: Any, _record: Any) -> None:
    """SQLite skips foreign keys and ON DELETE actions unless a connection opts in."""
    dbapi_connection.execute("PRAGMA foreign_keys=ON")


def build_engine(url: str) -> Engine:
    """SQLite gets no pool; Postgres gets the tuned one."""
    if url.startswith("sqlite"):
        engine = create_engine(
            url,
            connect_args={"check_same_thread": False, "timeout": 30},
        )
        event.listen(engine, "connect", _enable_sqlite_foreign_keys)
        return engine
    return create_engine(
        url,
        pool_pre_ping=True,
        pool_size=DB_POOL_SIZE,
        max_overflow=DB_MAX_OVERFLOW,
        pool_timeout=DB_POOL_TIMEOUT,
        pool_recycle=DB_POOL_RECYCLE,
    )


engine: Holder[Engine] = Holder(
    lambda: build_engine(settings.infra.database_url), on_reset=lambda e: e.dispose()
)


def get_engine() -> Engine:
    """Return the process's engine."""
    return engine.current()


def after_commit(db: Session, fn: Callable[[], None]) -> None:
    """Run ``fn`` once after ``db``'s next commit, or never if that rolls back.

    ``fn`` must not use ``db``.
    """
    transaction = db.get_nested_transaction() or db.get_transaction()
    db.info.setdefault(_AFTER_COMMIT_KEY, []).append((transaction, fn))


def _run_after_commit(session: Session) -> None:
    for _, fn in session.info.pop(_AFTER_COMMIT_KEY, ()):
        try:
            fn()
        except Exception:
            logger.warning("After-commit callback failed", exc_info=True)


def _within(
    transaction: SessionTransaction | None, ancestor: SessionTransaction
) -> bool:
    while transaction is not None:
        if transaction is ancestor:
            return True
        transaction = transaction.parent
    return False


def _publish_pending(session: Session) -> None:
    """Nudge the workers about this commit's jobs, then run its callbacks."""
    # A released savepoint fires after_commit too, but nothing is durable yet.
    if session.in_nested_transaction():
        return
    for kind in sorted(session.info.pop(nudge.PENDING_KEY, ())):
        nudge.current().publish(kind)
    _run_after_commit(session)


def _drop_pending(session: Session, previous_transaction: SessionTransaction) -> None:
    """Forget what a rolled-back transaction enqueued."""
    session.info.pop(nudge.PENDING_KEY, None)
    pending = session.info.pop(_AFTER_COMMIT_KEY, [])
    # A failed flush reports only its own subtransaction, yet rolls back up to the
    # nearest savepoint or the root, and no further event follows for that one.
    rolled_back = previous_transaction
    while not rolled_back.nested and rolled_back.parent is not None:
        rolled_back = rolled_back.parent
    if rolled_back.nested:
        session.info[_AFTER_COMMIT_KEY] = [
            entry for entry in pending if not _within(entry[0], rolled_back)
        ]


def _build_session_factory() -> sessionmaker[Session]:
    factory = sessionmaker(autocommit=False, autoflush=False, bind=get_engine())
    event.listen(factory, "after_commit", _publish_pending)
    # after_rollback does not fire for a transaction that never flushed.
    event.listen(factory, "after_soft_rollback", _drop_pending)
    return factory


session_factory: Holder[sessionmaker[Session]] = Holder(_build_session_factory)


def new_session() -> Session:
    """Open a session. Close it, or use it as a context manager."""
    return session_factory.current()()


def begin_write(db: Session) -> None:
    """Begin ``db``'s transaction holding the SQLite write lock, a no-op on Postgres.

    SQLite's busy timeout covers only a transaction's first lock, so a deferred one
    that reads, then writes, fails at once on a held write lock. ``db`` must have
    no transaction begun.
    """
    if db.get_bind().dialect.name != "sqlite":
        return
    if db.in_transaction():
        msg = "begin_write needs a session with no transaction begun"
        raise RuntimeError(msg)
    db.connection().exec_driver_sql("BEGIN IMMEDIATE")


@contextlib.contextmanager
def savepoint(db: Session) -> Generator[SessionTransaction]:
    """Open a savepoint that a rollback of the caller undoes too.

    SQLite's driver begins a transaction only before a write, so a savepoint that
    comes first would commit on release. It gets ``BEGIN IMMEDIATE``, because after a
    plain ``BEGIN`` one that reads first fails its later write at once on a held
    write lock.
    """
    if db.get_bind().dialect.name == "sqlite":
        connection = db.connection()
        # A session that has only read counts as begun, its driver does not.
        driver: Any = connection.connection.dbapi_connection
        if not driver.in_transaction:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
    with db.begin_nested() as transaction:
        yield transaction


def check_database() -> Check:
    """Health verdict from a `SELECT 1` through a fresh session."""
    try:
        with new_session() as session:
            session.execute(text("SELECT 1"))
    except Exception:
        logger.warning("Database health check failed", exc_info=True)
        return unhealthy("database unreachable")
    return healthy()


class DatabaseProbe:
    name = "database"

    async def check(self) -> Check:
        return await asyncio.to_thread(check_database)


class db_now(FunctionElement[datetime]):  # noqa: N801 - reads as a SQL function
    """Naive UTC from the database clock, shifted by ``offset``."""

    type: TypeEngine[datetime] = DateTime()
    inherit_cache = True
    # Part of the cache key, or a cached statement replays the first offset.
    _traverse_internals: list[tuple[str, InternalTraversal]] = [  # noqa: RUF012
        ("seconds", InternalTraversal.dp_plain_obj)
    ]

    def __init__(self, offset: timedelta = timedelta(0)) -> None:
        super().__init__()
        self.seconds = offset.total_seconds()


@compiles(db_now, "postgresql")
def _db_now_postgresql(element: db_now, compiler: object, **kw: object) -> str:
    del compiler, kw
    return f"(timezone('UTC', now()) + interval '{element.seconds:f} seconds')"


@compiles(db_now)
def _db_now_default(element: db_now, compiler: object, **kw: object) -> str:
    del compiler, kw
    # strftime with %f keeps millisecond resolution, which datetime() drops.
    return f"strftime('%Y-%m-%d %H:%M:%f', 'now', '{element.seconds:+f} seconds')"


class str_position(FunctionElement[int]):  # noqa: N801 - reads as a SQL function
    """1-based position of ``needle`` in ``text``, 0 when absent."""

    type: TypeEngine[int] = Integer()
    inherit_cache = True


@compiles(str_position, "postgresql")
def _str_position_postgresql(
    element: str_position, compiler: SQLCompiler, **kw: Any
) -> str:
    return f"strpos({compiler.process(element.clauses, **kw)})"


@compiles(str_position)
def _str_position_default(
    element: str_position, compiler: SQLCompiler, **kw: Any
) -> str:
    return f"instr({compiler.process(element.clauses, **kw)})"


def for_update_skip_locked[S: Select[Any]](stmt: S) -> S:
    """Lock the selected rows, skipping those another transaction holds.

    SQLite compiles ``FOR UPDATE`` away, its single writer keeps the claim correct.
    """
    return stmt.with_for_update(skip_locked=True)


def upsert(db: Session, model: type[Any]) -> postgresql.Insert | sqlite.Insert:
    """Return an insert into ``model``'s table that takes ``on_conflict_do_update``."""
    if db.get_bind().dialect.name == "postgresql":
        return postgresql.insert(model)
    return sqlite.insert(model)


class SweepLock(enum.IntEnum):
    """Advisory lock keys, fixed int64s so every instance contends on the same ones."""

    REAPER = 0x7079_7073_0000_0001
    RECONCILE = 0x7079_7073_0000_0002
    MONITORS = 0x7079_7073_0000_0003
    SETUP = 0x7079_7073_0000_0004
    STORE_GC = 0x7079_7073_0000_0005
    SITE_SWEEP = 0x7079_7073_0000_0006
    PREPARE = 0x7079_7073_0000_0007


# The first keys of the two-int advisory locks.
STORE_JOIN_NAMESPACE = 0x7079736A  # "pysj", per project
STORE_PENDING_NAMESPACE = 0x70797370  # "pysp", per run
FORK_NAMESPACE = 0x70796672  # "pyfr", per user
SIGNUP_NAMESPACE = 0x70797375  # "pysu", per email address
WORKDIR_NAMESPACE = 0x70797073  # "pyps", per project
HISTORY_NAMESPACE = 0x70796869  # "pyhi", per project


@dataclass(frozen=True)
class OwnerLock:
    """An advisory lock key per project, run, user or address, in its own namespace."""

    namespace: int
    owner_id: uuid.UUID


def try_advisory_xact_lock(db: Session, key: SweepLock | OwnerLock) -> bool:
    """Take a transaction advisory lock without waiting. Always True on SQLite."""
    if db.get_bind().dialect.name != "postgresql":
        return True
    args, params = _lock_args(key)
    sql = f"SELECT pg_try_advisory_xact_lock({args})"
    return bool(db.execute(text(sql), params).scalar_one())


def advisory_xact_lock(db: Session, key: SweepLock | OwnerLock) -> None:
    """Wait for a transaction advisory lock. A no-op on SQLite."""
    if db.get_bind().dialect.name != "postgresql":
        return
    args, params = _lock_args(key)
    db.execute(text(f"SELECT pg_advisory_xact_lock({args})"), params)


@contextlib.contextmanager
def try_session_lock(key: OwnerLock, lock_dir: Path) -> Generator[bool]:
    """Try once for a lock that outlives transactions, yielding whether it is held here.

    SQLite locks a file in ``lock_dir``, which excludes only within this machine.
    Postgres keeps the lock on a connection of its own, across machines.
    """
    engine = get_engine()
    if engine.dialect.name != "postgresql":
        lock_dir.mkdir(parents=True, exist_ok=True)
        name = f"{key.namespace:08x}-{key.owner_id}.lock"
        with (lock_dir / name).open("a") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                held = False
            else:
                held = True
            try:
                yield held
            finally:
                if held:
                    fcntl.flock(handle, fcntl.LOCK_UN)
        return
    args, params = _lock_args(key)
    with engine.connect() as conn:
        taken = conn.execute(text(f"SELECT pg_try_advisory_lock({args})"), params)
        held = bool(taken.scalar_one())
        try:
            # The lock outlives the transaction, which must not stay open for the body.
            conn.commit()
            yield held
        finally:
            # A failed unlock must not hide the body's error, a dead connection drops
            # the lock anyway.
            if held:
                with contextlib.suppress(Exception):
                    conn.rollback()
                    conn.execute(text(f"SELECT pg_advisory_unlock({args})"), params)
                    conn.commit()


def _lock_args(key: SweepLock | OwnerLock) -> tuple[str, dict[str, int]]:
    """Return the SQL arguments of an advisory lock function and their values."""
    if isinstance(key, OwnerLock):
        short = int.from_bytes(key.owner_id.bytes[:4], "big", signed=True)
        return ":ns, :key", {"ns": key.namespace, "key": short}
    return ":key", {"key": int(key)}
