"""Board entries: the figures a user pinned or hid on a record's board."""

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    TIMESTAMP,
    Boolean,
    ForeignKey,
    Index,
    String,
    Text,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func, text

from pypsa_app.backend.models.base import Base, str_enum, utcnow


class EntryOrigin(enum.StrEnum):
    """How an entry came to be, stored as a string."""

    ASKED = "asked"
    ADJUSTED = "adjusted"
    ADDED = "added"


class BoardKindName(enum.StrEnum):
    """The board kinds, stored as a string and named the way the UI does."""

    RESULTS = "results"
    INPUTS = "inputs"
    COMPARE = "compare"
    FIGURE = "figure"


class BoardEntry(Base):
    """One stored change to a board: an added, adjusted or hidden figure.

    A row with a ``slug`` overrides that catalogue slot. ``flipped`` marks a slot
    shown or hidden against its default, which an adjustment's ``document_id``
    covers and its removal brings back. A row without a slug is appended after the
    catalogue and points to the chart document it shows, none once that was deleted.
    """

    __tablename__ = "board_entries"
    __table_args__ = (
        Index(
            "uq_board_entries_slug",
            "project_id",
            "scope_kind",
            "scope_id",
            "slug",
            unique=True,
            sqlite_where=text("slug IS NOT NULL"),
            postgresql_where=text("slug IS NOT NULL"),
        ),
        Index(
            "uq_board_entries_document",
            "project_id",
            "scope_kind",
            "scope_id",
            "document_id",
            unique=True,
            sqlite_where=text("document_id IS NOT NULL"),
            postgresql_where=text("document_id IS NOT NULL"),
        ),
        Index("ix_board_entries_scope", "project_id", "scope_kind", "scope_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    scope_kind: Mapped[BoardKindName] = mapped_column(
        str_enum(BoardKindName), nullable=False
    )
    scope_id: Mapped[str] = mapped_column(Text, nullable=False)
    position: Mapped[int] = mapped_column(nullable=False)
    slug: Mapped[str | None] = mapped_column(String, nullable=True)
    document_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("documents.id", ondelete="SET NULL"), index=True, nullable=True
    )
    flipped: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )
    origin: Mapped[EntryOrigin] = mapped_column(str_enum(EntryOrigin), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, default=utcnow, server_default=func.now(), nullable=False
    )
