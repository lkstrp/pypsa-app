"""The one SQLite connection a process shares across its repositories."""

from __future__ import annotations

import sqlite3
import threading
from typing import TYPE_CHECKING

from console.store.migrations import StoreError, migrate

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["Database", "StoreError", "open_db"]

_MEMORY_PATH = ":memory:"
_BUSY_TIMEOUT_MS = 5000


class Database:
    """A migrated connection and the lock that serialises its users.

    FastAPI's sync routes run in a threadpool, so the connection is shared
    (`check_same_thread=False`) and every repository holds `lock` around each
    statement, reads included: a reader on the same connection would otherwise
    see a writer's uncommitted rows. Repositories own no connection.
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self.lock = threading.Lock()

    def close(self) -> None:
        with self.lock:
            self.conn.close()


def open_db(path: Path) -> Database:
    """Open (creating it when new) and migrate the store file at `path`."""
    if str(path) != _MEMORY_PATH:
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute(f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        migrate(conn)
    except BaseException:
        conn.close()
        raise
    return Database(conn)
