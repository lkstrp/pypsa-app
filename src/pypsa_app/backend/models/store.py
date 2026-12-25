"""The shared content store: pointers, snapshot headers and publish requests."""

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    JSON,
    TIMESTAMP,
    BigInteger,
    Boolean,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import false, func

from pypsa_app.backend.models.base import Base, str_enum, utcnow


class StoreTier(enum.StrEnum):
    """Which audience a pointer is readable by, stored as a string."""

    PUBLIC = "public"


class StoreNamespace(enum.StrEnum):
    """Whether a pointer row is a cache entry or a file of a project snapshot."""

    CACHE = "cache"
    SNAPSHOT = "snapshot"


class SnapshotCause(enum.StrEnum):
    """What made a snapshot or a publish request."""

    RUN = "run"
    TURN = "turn"
    UPLOAD = "upload"
    WRITE = "write"
    BACKFILL = "backfill"
    TEMPLATE = "template"


class SnapshotEntryKind(enum.StrEnum):
    """A snapshot row that holds no blob."""

    DIR = "dir"
    LINK = "link"


class StoreSnapshot(Base):
    """One header row per published version of a project's workdir."""

    __tablename__ = "store_snapshots"
    __table_args__ = (
        UniqueConstraint(
            "project_id", "version", name="uq_store_snapshots_project_version"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    bundle_hash: Mapped[str | None] = mapped_column(String(64))
    refs_digest: Mapped[str | None] = mapped_column(String(64))
    origin_url: Mapped[str | None] = mapped_column(Text)
    pinned_ref: Mapped[str | None] = mapped_column(Text)
    git_sha: Mapped[str | None] = mapped_column(String(64))
    tracked_links: Mapped[dict[str, str]] = mapped_column(
        JSON, nullable=False, default=dict
    )
    # The version the proposing site started from.
    base_version: Mapped[int] = mapped_column(Integer, nullable=False)
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("runs.id", ondelete="SET NULL")
    )
    # The chat message that caused the snapshot, no FK as messages come and go.
    message_id: Mapped[uuid.UUID | None] = mapped_column()
    cause: Mapped[SnapshotCause] = mapped_column(
        str_enum(SnapshotCause), nullable=False
    )
    # Exempt from retention. No api sets it yet.
    pinned: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )
    # Paths where this version's proposal overwrote a different hub change.
    conflicts: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, default=utcnow, server_default=func.now(), nullable=False
    )


class StoreSnapshotEntry(Base):
    """An empty folder or a symlink of a snapshot.

    Kept apart from ``store_pointers`` so blob readers never meet a row without one.
    """

    __tablename__ = "store_snapshot_entries"
    __table_args__ = (
        UniqueConstraint("snapshot_id", "path", name="uq_store_snapshot_entries_path"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("store_snapshots.id", ondelete="CASCADE"), nullable=False
    )
    path: Mapped[str] = mapped_column(String(512), nullable=False)
    kind: Mapped[SnapshotEntryKind] = mapped_column(
        str_enum(SnapshotEntryKind), nullable=False
    )
    # A link's target, relative to the link's directory.
    target: Mapped[str | None] = mapped_column(Text)
    mtime_ns: Mapped[int | None] = mapped_column(BigInteger)
    mode: Mapped[int | None] = mapped_column(Integer)


class StorePublishRequest(Base):
    """A request for the publish job to snapshot a project."""

    __tablename__ = "store_publish_requests"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    cause: Mapped[SnapshotCause] = mapped_column(
        str_enum(SnapshotCause), nullable=False
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("runs.id", ondelete="SET NULL")
    )
    message_id: Mapped[uuid.UUID | None] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, default=utcnow, server_default=func.now(), nullable=False
    )


class StorePointer(Base):
    """Maps a store key, ``<name>`` or ``<name>/<relpath>``, to a blob in the bucket."""

    __tablename__ = "store_pointers"
    __table_args__ = (
        Index(
            "uq_store_pointers_cache_key",
            "tier",
            "key",
            unique=True,
            sqlite_where=text("namespace = 'cache'"),
            postgresql_where=text("namespace = 'cache'"),
        ),
        Index(
            "uq_store_pointers_snapshot_path",
            "snapshot_id",
            "key",
            unique=True,
            sqlite_where=text("namespace = 'snapshot'"),
            postgresql_where=text("namespace = 'snapshot'"),
        ),
        Index("ix_store_pointers_hash", "hash"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tier: Mapped[StoreTier] = mapped_column(str_enum(StoreTier), nullable=False)
    namespace: Mapped[StoreNamespace] = mapped_column(
        str_enum(StoreNamespace),
        default=StoreNamespace.CACHE,
        server_default=StoreNamespace.CACHE.value,
        nullable=False,
    )
    # Set on snapshot rows, which the snapshot owns and deletes with it.
    snapshot_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("store_snapshots.id", ondelete="CASCADE")
    )
    key: Mapped[str] = mapped_column(String(512), nullable=False)
    hash: Mapped[str] = mapped_column(String(64), nullable=False)
    size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # File metadata of snapshot rows.
    mtime_ns: Mapped[int | None] = mapped_column(BigInteger)
    mode: Mapped[int | None] = mapped_column(Integer)
    tracked: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )
    # The run that wrote the pointer, kept when the run is deleted.
    producer_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("runs.id", ondelete="SET NULL")
    )
    # Last lookup of a cache row, touched at most hourly. Null on snapshot rows.
    last_used_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, default=utcnow, server_default=func.now(), nullable=False
    )


class StoreName(Base):
    """One row per pointer name, so a file and a tree pointer of one name conflict."""

    __tablename__ = "store_names"
    __table_args__ = (
        UniqueConstraint("tier", "name", name="uq_store_names_tier_name"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tier: Mapped[StoreTier] = mapped_column(str_enum(StoreTier), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)


class StorePendingUpload(Base):
    """A blob a run was handed a presigned url for, protected from the collector."""

    __tablename__ = "store_pending_uploads"
    __table_args__ = (
        UniqueConstraint(
            "digest", "run_id", name="uq_store_pending_uploads_digest_run"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    digest: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, default=utcnow, server_default=func.now(), nullable=False
    )


class StoreGcCandidate(Base):
    """A blob the collector found unreachable, its grace running from this row."""

    __tablename__ = "store_gc_candidates"

    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    first_unreachable_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, default=utcnow, server_default=func.now(), nullable=False
    )


class StoreGcState(Base):
    """When a paced worker pass last ran, one row per pass kind.

    `id` 1 is the collector, 2 the site sweep. Stored so the pass interval holds
    across worker processes.
    """

    __tablename__ = "store_gc_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    last_pass_at: Mapped[datetime | None] = mapped_column(TIMESTAMP, nullable=True)
