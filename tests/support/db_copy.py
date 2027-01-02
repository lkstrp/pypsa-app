"""Copy every row of the test database and put the copy back, as a dump would."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, insert, null, select

from pypsa_app.backend.models.base import Base

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


@dataclass(frozen=True)
class DatabaseCopy:
    """The rows of each table, by table name."""

    rows: dict[str, list[dict[str, Any]]]


def copy_database(db: Session) -> DatabaseCopy:
    """Return the committed rows of every table."""
    db.rollback()
    return DatabaseCopy(
        {
            table.name: [dict(row) for row in db.execute(select(table)).mappings()]
            for table in Base.metadata.sorted_tables
        }
    )


def restore_database(db: Session, copy: DatabaseCopy) -> None:
    """Replace every row with those of `copy` and commit.

    Foreign keys that point in a circle must be null in `copy`.
    """
    db.rollback()
    for table in reversed(Base.metadata.sorted_tables):
        db.execute(delete(table))
    for table in Base.metadata.sorted_tables:
        for row in copy.rows[table.name]:
            # A plain None would store the JSON value null in a JSON column.
            values = {k: null() if v is None else v for k, v in row.items()}
            db.execute(insert(table).values(values))
    db.commit()
    db.expire_all()
