"""Small tables an opened record builds once and shares between its readers.

They are ordinary tables on the record's shared connection, so every reader's
cursor sees them and they go when the record closes. Nothing is written to the
record. A build runs on a cursor of its own and may use only shared views and
tables, never a reader's TEMP objects.
"""

from __future__ import annotations

import threading
from collections import Counter
from typing import TYPE_CHECKING

from recordstats.assets import buses_select, ports_select
from recordstats.errors import RecordStatsError
from recordstats.limits import MAX_TABLE_BYTES
from recordstats.record import read_error

if TYPE_CHECKING:
    from collections.abc import Callable

    from duckdb import DuckDBPyConnection

    from recordstats.views import RecordViews


class RecordTables:
    """The registry of one record's tables, each built on first use.

    Every method returns a table name ready to put into SQL. One lock per table
    makes concurrent callers wait for one build. A build that fails leaves no
    table behind and the next caller tries again.
    """

    def __init__(self, views: RecordViews, table_bytes: int = MAX_TABLE_BYTES) -> None:
        self._views = views
        self._table_bytes = table_bytes
        self._locks: dict[str, threading.Lock] = {}
        self._built: set[str] = set()
        # Finished builds by table name.
        self.builds: Counter[str] = Counter()

    def snapshots(self) -> str:
        """`sid, period, snapshot, objective, generators, stores`.

        `sid` numbers the snapshots by period and snapshot.
        """
        return self._once("snapshots", self._build_snapshots)

    def buses(self) -> str:
        """`bid, name, carrier, country, location, unit`, one row per bus name."""
        return self._once("buses", self._build_buses)

    def ports(self) -> str:
        """Every port of every component, inactive ones too.

        The columns are those of `stat_ports`, see `recordstats.assets`.
        """
        return self._once("ports", self._build_ports)

    def kept(
        self,
        name: str,
        rows: int,
        row_bytes: int,
        build: Callable[[DuckDBPyConnection, str], object],
        *,
        text_bytes: int = 0,
    ) -> str | None:
        """Return the table `name`, which `build(cursor, table)` creates.

        `rows` is the most rows it can have, `text_bytes` the length of its text.
        `None`, without building, when `rows * row_bytes + text_bytes` is over the
        record's limit.
        """
        if rows * row_bytes + text_bytes > self._table_bytes:
            return None
        return self._once(name, build)

    def _once(
        self, name: str, build: Callable[[DuckDBPyConnection, str], object]
    ) -> str:
        table = '"_tab_' + name.replace('"', '""') + '"'
        # `setdefault` is atomic, so every caller of `name` gets the same lock.
        with self._locks.setdefault(name, threading.Lock()):
            if name not in self._built:
                self._build(table, build)
                self._built.add(name)
                self.builds[name] += 1
        return table

    def _build(
        self, table: str, build: Callable[[DuckDBPyConnection, str], object]
    ) -> None:
        # Only the cursor is made under the views' lock, never the build.
        with self._views.lock:
            cursor = self._views.con.cursor()
        done = False
        try:
            build(cursor, table)
            done = True
        except RecordStatsError:
            raise
        except Exception as exc:
            raise read_error(exc, "the record could not be queried") from exc
        finally:
            try:
                if not done:
                    cursor.execute(f"DROP TABLE IF EXISTS {table}")
            finally:
                cursor.close()

    def _build_snapshots(self, cursor: DuckDBPyConnection, table: str) -> None:
        weightings = self._views.snapshot_weightings
        cursor.execute(
            f"CREATE TABLE {table} AS SELECT "  # noqa: S608
            "(row_number() OVER (ORDER BY period, snapshot))::BIGINT AS sid, * "
            f'FROM "{weightings}" ORDER BY sid'
        )

    def _build_buses(self, cursor: DuckDBPyConnection, table: str) -> None:
        cursor.execute(f"CREATE TABLE {table} AS {buses_select(self._views)}")

    def _build_ports(self, cursor: DuckDBPyConnection, table: str) -> None:
        def scalar(sql: str) -> float | None:
            row = cursor.execute(sql).fetchone()
            return None if row is None else row[0]

        select = ports_select(self._views, self.buses(), scalar)
        cursor.execute(f"CREATE TABLE {table} AS {select}")
