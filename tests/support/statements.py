"""Capture of the SQL the engine runs."""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import event

from pypsa_app.backend.database import get_engine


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
