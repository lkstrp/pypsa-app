"""The job queue, worker instances and runtime settings."""

import uuid
from datetime import datetime

from sqlalchemy import (
    TIMESTAMP,
    Boolean,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import (
    Mapped,
    mapped_column,
)
from sqlalchemy.sql import false, text

from pypsa_app.backend.models.base import Base, Created, RowId, Updated


class Job(Base):
    """One unit of work for the worker, claimed through a lease.

    Status-less, the business row (run, task) keeps the domain status.
    """

    __tablename__ = "jobs"
    __table_args__ = (
        Index("ix_jobs_claim", "kind", "done_at", "lease_until"),
        # One held row per group, so two claimers can never both win a group.
        Index(
            "uq_jobs_group_held",
            "group_key",
            unique=True,
            sqlite_where=text("claimed_by IS NOT NULL AND done_at IS NULL"),
            postgresql_where=text("claimed_by IS NOT NULL AND done_at IS NULL"),
        ),
        Index(
            "uq_jobs_ref_open",
            "kind",
            "ref_id",
            unique=True,
            sqlite_where=text("done_at IS NULL"),
            postgresql_where=text("done_at IS NULL"),
        ),
    )

    id: Mapped[RowId]
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    ref_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    group_key: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[Created]
    # No foreign key: the reaper deletes instances and their jobs in either order.
    claimed_by: Mapped[uuid.UUID | None] = mapped_column()
    lease_until: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    # Not due before this, set by a failed or snoozed child's backoff.
    run_after: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    cancel_requested: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )
    # Why the flag was set, so the worker that settles a held run can record it.
    cancel_reason: Mapped[str | None] = mapped_column(String)
    attempts: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    done_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)


class Instance(Base):
    """One running api or worker process, alive while its heartbeat is fresh.

    Rows owned by an instance carry its id without a foreign key, so the reaper
    deletes instances and the rows they owned in either order.
    """

    __tablename__ = "instances"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    started_at: Mapped[datetime] = mapped_column(TIMESTAMP, nullable=False)
    heartbeat_at: Mapped[datetime] = mapped_column(TIMESTAMP, nullable=False)
    hostname: Mapped[str] = mapped_column(String(255))
    pid: Mapped[int] = mapped_column(Integer)
    # Capacities served, comma-padded (",run,task,") so LIKE ',<kind>,' is exact.
    kinds: Mapped[str] = mapped_column(
        String(64), default=",", server_default=",", nullable=False
    )


class RuntimeSetting(Base):
    """Overrides of `restart`/`live` settings fields, keyed by dotted field name.

    The value is JSON-encoded. A credential's row also holds the address it was
    saved for, as a JSON object of its address fields. Any mode.
    """

    __tablename__ = "runtime_settings"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    sent_to: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[Updated]
    updated_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
