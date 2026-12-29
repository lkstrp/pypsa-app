"""Capture of the SQL the engine runs."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

from sqlalchemy import event

from pypsa_app.backend.database import get_engine


@dataclass
class Statements:
    """The SQL the engine ran inside a `captured_statements` block."""

    executed: list[tuple[str, bool]] = field(default_factory=list)

    def touching(self, table: str) -> list[tuple[str, bool]]:
        return [(sql, many) for sql, many in self.executed if table in sql]


@contextmanager
def captured_statements() -> Iterator[Statements]:
    """Record every `(statement, executemany)` the engine runs in the block."""
    captured = Statements()

    def _capture(conn, cursor, statement, parameters, context, executemany) -> None:
        captured.executed.append((statement, executemany))

    engine = get_engine()
    event.listen(engine, "before_cursor_execute", _capture)
    try:
        yield captured
    finally:
        event.remove(engine, "before_cursor_execute", _capture)
