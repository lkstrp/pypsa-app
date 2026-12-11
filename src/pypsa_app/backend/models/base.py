"""The declarative base and the column helpers every table module shares."""

import enum
from datetime import UTC, datetime

from sqlalchemy import Enum
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


def utcnow() -> datetime:
    """Naive UTC, matching the TIMESTAMP WITHOUT TIME ZONE columns.

    Stamped in Python because a report's updated_at is its optimistic-concurrency token
    and SQLite's CURRENT_TIMESTAMP has second resolution.
    """
    return datetime.now(UTC).replace(tzinfo=None)


def stamp_matches(stored: datetime, token: datetime) -> bool:
    """Whether a client-echoed ``updated_at`` matches the stored naive-UTC one.

    A zoned echo is converted first, else it would never match and every save
    would 409.
    """
    if token.tzinfo is not None:
        token = token.astimezone(UTC).replace(tzinfo=None)
    return token == stored


def str_enum(enum_cls: type[enum.Enum]) -> Enum:
    """Store an enum's values as a VARCHAR(32), never a native database enum.

    A native type needs an ``ALTER TYPE`` per new member and cannot drop one.
    """
    return Enum(
        enum_cls,
        native_enum=False,
        length=32,
        values_callable=lambda e: [m.value for m in e],
    )
