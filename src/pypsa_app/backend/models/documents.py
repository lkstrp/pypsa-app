"""Documents: one record per document and one row per saved version."""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    JSON,
    TIMESTAMP,
    Boolean,
    ForeignKey,
    Index,
    Integer,
    String,
    false,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func

from pypsa_app.backend.models.base import Base, utcnow

if TYPE_CHECKING:
    from pypsa_app.backend.models.projects import Project


class Document(Base):
    """A report, map, chart or table of a project. Its content lives in its versions."""

    __tablename__ = "documents"
    __table_args__ = (
        # A null slug never collides, so only slugged kinds are held unique.
        Index(
            "uq_documents_project_kind_slug", "project_id", "kind", "slug", unique=True
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    project: Mapped["Project"] = relationship(foreign_keys=[project_id])

    kind: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(String(255))
    # The agent-facing handle of a report: fixed at creation.
    slug: Mapped[str | None] = mapped_column(String(255), nullable=True)
    listed: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=true(), nullable=False
    )
    # The reply whose write listed a chat's chart, which undo of it unlists again.
    listed_by_message_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_messages.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    # Listed by a user's Keep, which undo of the turn that made it leaves alone.
    kept: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )

    # A rename adds no version, so undo reads this to see one made after the turn.
    renamed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, default=utcnow, server_default=func.now(), nullable=False
    )


class DocumentVersion(Base):
    """One saved body. The highest number of a document is its current state."""

    __tablename__ = "document_versions"

    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True
    )
    number: Mapped[int] = mapped_column(Integer, primary_key=True)
    body: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)

    author_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    by_assistant: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )
    message_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_messages.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    autosave: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, default=utcnow, server_default=func.now(), nullable=False
    )
