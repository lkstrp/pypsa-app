"""Projects and their members."""

import enum
import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    TIMESTAMP,
    Boolean,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import (
    Mapped,
    mapped_column,
    relationship,
)
from sqlalchemy.sql import false, func

from pypsa_app.backend.models.base import Base, str_enum, utcnow
from pypsa_app.backend.models.store import SnapshotCause

if TYPE_CHECKING:
    from pypsa_app.backend.models.accounts import User


class ProjectRole(enum.StrEnum):
    """A user's project-scoped role, gating what they may do within it.

    Ranked viewer < editor < owner, always resolved per user and project
    rather than read off a row directly.
    """

    OWNER = "owner"
    EDITOR = "editor"
    VIEWER = "viewer"


class SourceState(enum.StrEnum):
    """Whether a template-bound project holds its source yet."""

    UNFILLED = "unfilled"
    FILLED = "filled"


class WorkflowTemplate(Base):
    """A registry model's source at one pinned commit, held by a holder project.

    The holder project owns the one published snapshot; `version` is null until
    that snapshot exists.
    """

    __tablename__ = "workflow_templates"
    __table_args__ = (
        UniqueConstraint(
            "model_id", "commit", name="uq_workflow_templates_model_commit"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    model_id: Mapped[str] = mapped_column(String(255))
    commit: Mapped[str] = mapped_column(String(40))
    pinned_ref: Mapped[str] = mapped_column(Text)
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), unique=True
    )
    version: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, default=utcnow, server_default=func.now(), nullable=False
    )


class Project(Base):
    """A container grouping networks, runs, sessions and reports under one owner."""

    __tablename__ = "projects"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)

    name: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text)

    # The project this one was copied from, null once that is deleted.
    forked_from_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), index=True, default=None
    )

    # Null means provisioned under projects_path/{id}. Unique per directory.
    path: Mapped[str | None] = mapped_column(Text, unique=True)

    # The device and inode of the folder at `path`, by which a move is told.
    folder_identity: Mapped[str | None] = mapped_column(String(64))

    # An app-owned project's origin. Read both through `current_workflow`.
    workflow_url: Mapped[str | None] = mapped_column(Text)

    # The registry model bound to the project, fixed at creation.
    model_id: Mapped[str | None] = mapped_column(Text)

    # The template's pinned ref the project was filled from.
    workflow_ref: Mapped[str | None] = mapped_column(Text)

    workflow_error: Mapped[str | None] = mapped_column(Text)

    # An app-owned project's immutable commit, which the diff story measures against.
    workflow_sha: Mapped[str | None] = mapped_column(String(40))

    # The template this project's source comes from, null outside the scheme.
    template_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey(
            "workflow_templates.id",
            ondelete="SET NULL",
            use_alter=True,
            name="fk_projects_template_id",
        ),
        index=True,
    )

    # Null means the project sits outside the template scheme.
    source_state: Mapped[SourceState | None] = mapped_column(str_enum(SourceState))

    # Latest published snapshot version, null until the first publish.
    snapshot_version: Mapped[int | None] = mapped_column(Integer)

    # What had completed by then is in the history, see `services/projects/history`.
    committed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP, default=None)

    # When true, active users without a membership row get implicit VIEWER access.
    instance_visible: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False, index=True
    )
    # True until a rename or the auto-naming turn replaces the placeholder `name`.
    name_is_default: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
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

    members: Mapped[list["ProjectMember"]] = relationship(
        cascade="all, delete-orphan", passive_deletes=True
    )


class ProjectMember(Base):
    """One user's explicit role on a project. Composite PK, no surrogate id.

    Always resolved through ``policy.effective_role`` rather than read
    directly, a membership row is only one input among several.
    """

    __tablename__ = "project_members"

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    role: Mapped[ProjectRole] = mapped_column(str_enum(ProjectRole), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, default=utcnow, server_default=func.now(), nullable=False
    )

    user: Mapped["User"] = relationship(foreign_keys=[user_id])


class WorkdirWrite(Base):
    """Who wrote a workdir file through the app, until a commit holds it."""

    __tablename__ = "workdir_writes"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    path: Mapped[str] = mapped_column(Text)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    # The reply whose tool call wrote the file, NULL for a write of the user's own.
    # No FK as messages come and go.
    message_id: Mapped[uuid.UUID | None] = mapped_column()
    # `upload` or `write`.
    cause: Mapped[SnapshotCause] = mapped_column(str_enum(SnapshotCause))
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, default=utcnow, server_default=func.now(), nullable=False
    )
