"""Capture and rewriting of the SQL the engine runs."""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from sqlalchemy import event, select

from pypsa_app.backend.database import db_now, get_engine, new_session
from pypsa_app.backend.models import utcnow


@dataclass(frozen=True)
class Execution:
    """One statement with its bound values and where it ran."""

    sql: str
    values: tuple[Any, ...]
    on_loop: bool


def _on_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


@dataclass
class Statements:
    """The SQL the engine ran inside a `captured_statements` block."""

    executed: list[tuple[str, bool]] = field(default_factory=list)
    executions: list[Execution] = field(default_factory=list)

    def selects_from(self, table: str) -> list[Execution]:
        return [e for e in self.executions if f"FROM {table}" in e.sql]

    def touching(self, table: str) -> list[tuple[str, bool]]:
        return [(sql, many) for sql, many in self.executed if table in sql]


@contextmanager
def captured_statements() -> Iterator[Statements]:
    """Record every `(statement, executemany)` the engine runs in the block."""
    captured = Statements()

    def _capture(conn, cursor, statement, parameters, context, executemany) -> None:
        captured.executed.append((statement, executemany))
        # sqlite binds positionally, Postgres by name.
        values = parameters.values() if isinstance(parameters, dict) else parameters
        captured.executions.append(
            Execution(statement, tuple(values), _on_event_loop())
        )

    engine = get_engine()
    event.listen(engine, "before_cursor_execute", _capture)
    try:
        yield captured
    finally:
        event.remove(engine, "before_cursor_execute", _capture)


@contextmanager
def database_clock_ahead(ahead: timedelta) -> Iterator[None]:
    """Run the block with ``db_now`` reading ``ahead`` of the app clock."""
    seconds = f"{ahead.total_seconds():+f} seconds"

    def _shift(conn, cursor, statement, parameters, context, executemany):
        shifted = statement.replace(
            "timezone('UTC', now())", f"timezone('UTC', now() + interval '{seconds}')"
        ).replace("%f', 'now', ", f"%f', 'now', '{seconds}', ")
        return shifted, parameters

    engine = get_engine()
    event.listen(engine, "before_cursor_execute", _shift, retval=True)
    try:
        # Fails here when `db_now` compiles to SQL the rewrite no longer matches.
        with new_session() as db:
            assert db.scalars(select(db_now())).one() - utcnow() > ahead / 2
        yield
    finally:
        event.remove(engine, "before_cursor_execute", _shift)
