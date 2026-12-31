"""The declarative base and the column helpers every table module shares."""

import enum
import uuid
from datetime import UTC, datetime
from typing import Annotated

from sqlalchemy import TIMESTAMP, Enum
from sqlalchemy.orm import DeclarativeBase, mapped_column


class Base(DeclarativeBase):
    pass


def utcnow() -> datetime:
    """Naive UTC, matching the TIMESTAMP WITHOUT TIME ZONE columns.

    The clock for created, updated and last-login times. ``database.db_now`` is the one
    for leases, heartbeats and due times that other processes compare.
    """
    return datetime.now(UTC).replace(tzinfo=None)


# ``nullable`` comes from the annotation, so ``Mapped[Created | None]`` may be empty.
RowId = Annotated[uuid.UUID, mapped_column(primary_key=True, default=uuid.uuid4)]
Created = Annotated[datetime, mapped_column(TIMESTAMP, default=utcnow)]
Updated = Annotated[datetime, mapped_column(TIMESTAMP, default=utcnow, onupdate=utcnow)]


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
