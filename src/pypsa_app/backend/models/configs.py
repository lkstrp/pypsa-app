"""Run configs: a named draft over a base, and the immutable revisions cut from it."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    TIMESTAMP,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func

from pypsa_app.backend.models.base import Base, utcnow


class Config(Base):
    """A named config of a project: one mutable draft over a base.

    `draft` is an ordered list of `{path, op, value?, author_kind, author_id,
    written_at}` entries, applied in order over the base.
    """

    __tablename__ = "configs"
    __table_args__ = (UniqueConstraint("project_id", "name"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(255))
    # Null means the workflow default.
    based_on_config_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("configs.id"), index=True
    )
    draft: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    # Bumped on every draft write.
    draft_version: Mapped[int] = mapped_column(Integer, default=0)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, default=utcnow, server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP,
        default=utcnow,
        onupdate=utcnow,
        server_default=func.now(),
        nullable=False,
    )


class ConfigRevision(Base):
    """An immutable cut of a config's draft, numbered 1..n per config."""

    __tablename__ = "config_revisions"
    __table_args__ = (UniqueConstraint("config_id", "number"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    config_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("configs.id", ondelete="CASCADE"), index=True
    )
    config: Mapped[Config] = relationship(foreign_keys=[config_id])
    number: Mapped[int] = mapped_column(Integer)
    change_set: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    note: Mapped[str | None] = mapped_column(Text)
    # The base config's revision this resolved against, null on the default.
    base_revision_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("config_revisions.id"), index=True
    )
    workflow_sha: Mapped[str] = mapped_column(String(40))
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    # user, assistant or import.
    created_by_kind: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, default=utcnow, server_default=func.now(), nullable=False
    )
