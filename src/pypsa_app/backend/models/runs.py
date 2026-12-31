"""Runs, their snakemake jobs and the compute backends they target."""

import enum
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    JSON,
    TIMESTAMP,
    BigInteger,
    Boolean,
    Column,
    Float,
    ForeignKey,
    Integer,
    String,
    Table,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import (
    Mapped,
    column_property,
    mapped_column,
    relationship,
)
from sqlalchemy.sql import exists, func, true

from pypsa_app.backend.models.base import Base, str_enum, utcnow
from pypsa_app.backend.models.infra import Job

if TYPE_CHECKING:
    from pypsa_app.backend.models.accounts import User
    from pypsa_app.backend.models.agent import AgentSession
    from pypsa_app.backend.models.projects import Project


backend_allowlist = Table(
    "backend_allowlist",
    Base.metadata,
    Column(
        "user_id",
        Uuid,
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column(
        "backend_id",
        Uuid,
        ForeignKey("compute_backends.id", ondelete="CASCADE"),
        primary_key=True,
    ),
)


class ComputeBackendRow(Base):
    """A registered compute backend (`local` or `slurm-ssh`).

    A ``restricted`` one is for admins and its ``allowlist_users`` alone, so an empty
    list means nobody else. ``services/runs/backends.get_user_backends`` decides who
    may use it.
    """

    __tablename__ = "compute_backends"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(255), unique=True)
    # Dispatch kind, a name registered in the backend-kind registry.
    type: Mapped[str] = mapped_column(String(32))
    is_active: Mapped[bool] = mapped_column(default=True)
    # The backends file's `default: true`, the one a nameless run lands on.
    is_default: Mapped[bool] = mapped_column(default=False)
    # Closed unless whoever creates or edits the row opens it.
    restricted: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP, server_default=func.now()
    )
    # Stamped in Python, so a batched UPDATE of several rows needs no server now().
    updated_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP, server_default=func.now(), onupdate=utcnow
    )

    allowlist_users: Mapped[list["User"]] = relationship(secondary=backend_allowlist)


class RunStatus(enum.StrEnum):
    """Coarse run status shared by every execution backend.

    Mapped from the backend's states in ``services/runs/status.py``.
    """

    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    CRASHED = "CRASHED"


class RunTransfer(enum.StrEnum):
    """How a run's files reach its backend and its results come back."""

    IN_PLACE = "in_place"
    BUCKET = "bucket"
    RSYNC = "rsync"


class RunDelivery(enum.StrEnum):
    """Whether a run's changes still have to reach the project."""

    # Nothing to deliver.
    NONE = "none"
    PENDING = "pending"
    DONE = "done"


class RunLogState(enum.StrEnum):
    """Where a run's console log stands, NULL until its first byte or archive job."""

    NONE = "none"
    LIVE = "live"
    ARCHIVING = "archiving"
    ARCHIVED = "archived"
    LOCAL = "local"
    PARTIAL = "partial"
    LOST = "lost"


# States the archive job leaves a log in for good.
FINAL_LOG_STATES = frozenset(
    {
        RunLogState.NONE,
        RunLogState.ARCHIVED,
        RunLogState.LOCAL,
        RunLogState.PARTIAL,
        RunLogState.LOST,
    }
)


class RunJobStatus(enum.StrEnum):
    """Coarse status of one Snakemake job within a run."""

    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class RunJobCache(enum.StrEnum):
    """Whether a completed job reused or populated Snakemake's job cache."""

    HIT = "HIT"
    STORED = "STORED"


class RunJobCauseClass(enum.StrEnum):
    """Why a job failed, as filed by the hub's rules or the diagnosis node."""

    CONFIG = "config"
    INPUT_DATA = "input-data"
    SOLVER = "solver"
    RESOURCE_KILL = "resource-kill"
    EXTERNAL_TRANSIENT = "external-transient"
    SCHEDULER_INFRA = "scheduler-infra"
    UNKNOWN = "unknown"


class RunJob(Base):
    """One Snakemake job within a run, projected from the backend's event stream.

    Written only by ``apply_events`` in ``services/runs/record.py``.
    """

    __tablename__ = "run_jobs"
    __table_args__ = (
        UniqueConstraint(
            "run_id", "snakemake_job_id", name="uq_run_jobs_run_snakemake_job"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("runs.id", ondelete="CASCADE"),
        index=True,
    )
    snakemake_job_id: Mapped[int] = mapped_column(Integer)
    rule: Mapped[str] = mapped_column(String(255), index=True)
    wildcards: Mapped[Any | None] = mapped_column(JSON)
    resources: Mapped[Any | None] = mapped_column(JSON)
    threads: Mapped[int | None] = mapped_column(Integer)
    inputs: Mapped[list[str] | None] = mapped_column(JSON)
    outputs: Mapped[list[str] | None] = mapped_column(JSON)
    status: Mapped[RunJobStatus] = mapped_column(
        str_enum(RunJobStatus),
        default=RunJobStatus.QUEUED,
        nullable=False,
    )
    started_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    finished_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    shellcmd: Mapped[str | None] = mapped_column(Text)
    log_path: Mapped[str | None] = mapped_column(Text)
    benchmark_path: Mapped[str | None] = mapped_column(Text)
    error_message: Mapped[str | None] = mapped_column(Text)
    traceback: Mapped[str | None] = mapped_column(Text)
    wall_seconds: Mapped[float | None] = mapped_column(Float)
    max_rss_mb: Mapped[float | None] = mapped_column(Float)
    cpu_seconds: Mapped[float | None] = mapped_column(Float)
    io_in_mb: Mapped[float | None] = mapped_column(Float)
    io_out_mb: Mapped[float | None] = mapped_column(Float)
    cache: Mapped[RunJobCache | None] = mapped_column(
        str_enum(RunJobCache), nullable=True
    )
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    scheduler_job_id: Mapped[str | None] = mapped_column(String(64))
    cause_class: Mapped[RunJobCauseClass | None] = mapped_column(
        str_enum(RunJobCauseClass), nullable=True
    )
    cause: Mapped[str | None] = mapped_column(Text)


class RunLogSegment(Base):
    """One live console segment of a run, uploaded to the bucket by digest.

    Covers bytes ``[offset, offset + length)`` of the console. ``cursor`` is the
    backend offset the segment's end maps to, None when the cut had no drain
    marker. Rows exist only while the log is live, compaction folds them into the
    archive blob.
    """

    __tablename__ = "run_log_segments"
    __table_args__ = (
        UniqueConstraint("run_id", "seq", name="uq_run_log_segments_run_seq"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("runs.id", ondelete="CASCADE"),
        index=True,
    )
    seq: Mapped[int] = mapped_column(Integer)
    offset: Mapped[int] = mapped_column(BigInteger)
    length: Mapped[int] = mapped_column(BigInteger)
    digest: Mapped[str] = mapped_column(String(64), index=True)
    cursor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP, default=utcnow)


class RunInput(Base):
    """A data file outside git at dispatch, ``size`` and ``hash`` null with a reason."""

    __tablename__ = "run_inputs"
    __table_args__ = (
        UniqueConstraint("run_id", "path", name="uq_run_inputs_run_path"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"))
    path: Mapped[str] = mapped_column(Text)
    size: Mapped[int | None] = mapped_column(BigInteger)
    hash: Mapped[str | None] = mapped_column(String(64), index=True)
    reason: Mapped[str | None] = mapped_column(String(16))


class Run(Base):
    """Persists run metadata for statistics.

    Job metadata lives on ``run_jobs`` rows and outlives the backend's own job.
    """

    __tablename__ = "runs"

    # The app's own identity for the run, used in URLs.
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    backend_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("compute_backends.id", ondelete="SET NULL"),
        index=True,
    )
    backend: Mapped["ComputeBackendRow | None"] = relationship(
        foreign_keys=[backend_id]
    )
    # Cascades with the project.
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    project: Mapped["Project"] = relationship(foreign_keys=[project_id])
    # Who dispatched the run, nulled when that user is deleted.
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True, nullable=True
    )
    # Set when an agent turn created the run, so the run links back to its chat.
    agent_session_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_sessions.id", ondelete="SET NULL"),
        index=True,
    )
    agent_session: Mapped["AgentSession | None"] = relationship(
        foreign_keys=[agent_session_id]
    )
    # Set when the run executes a study's bundle.
    study_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("studies.id", ondelete="SET NULL"), index=True
    )
    created_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP, server_default=func.now()
    )

    # Job creation inputs (set once at creation, never synced)
    workflow: Mapped[str] = mapped_column(Text)
    configfile: Mapped[str | None] = mapped_column(String(512))
    snakemake_args: Mapped[Any | None] = mapped_column(JSON)
    # The `keep` patterns of the workflow's workdir-layout.yaml, workdir-relative.
    keep: Mapped[Any | None] = mapped_column(JSON)
    # Deferred so list queries skip the text, paired with a SQL-computed presence flag.
    config_snapshot: Mapped[str | None] = mapped_column(Text, deferred=True)
    # The run folder's record as dispatched, which the launch puts back on disk.
    record_snapshot: Mapped[str | None] = mapped_column(Text, deferred=True)
    has_config_snapshot: Mapped[bool] = column_property(config_snapshot.isnot(None))
    # A cancel was requested on the run's open job and the worker has not settled it.
    cancelling: Mapped[bool] = column_property(
        exists().where(
            Job.kind == "run",
            Job.ref_id == id,  # noqa: A003
            Job.done_at.is_(None),
            Job.cancel_requested.is_(true()),
        ),
    )

    # sha256 hex of the run's store bearer token, never the token itself.
    store_token_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    # Digest of the console log stored as a blob, null until it is uploaded.
    log_hash: Mapped[str | None] = mapped_column(String(64))

    # Job metadata (synced from the backend)
    git_sha: Mapped[str | None] = mapped_column(String(64))
    # The user's HEAD at dispatch in a registered folder, below the app's commits.
    user_head_sha: Mapped[str | None] = mapped_column(String(64))
    delivery: Mapped[RunDelivery] = mapped_column(
        str_enum(RunDelivery), default=RunDelivery.NONE, nullable=False
    )
    publish_conflicts: Mapped[list[str] | None] = mapped_column(JSON)
    # Null until the run launches.
    transfer: Mapped[RunTransfer | None] = mapped_column(str_enum(RunTransfer))
    # Null until a delivery settles.
    files_not_applied: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True))
    # Why a delivery is waiting, or what it left out.
    delivery_note: Mapped[str | None] = mapped_column(Text)
    status: Mapped[RunStatus] = mapped_column(
        str_enum(RunStatus),
        default=RunStatus.QUEUED,
        nullable=False,
    )
    exit_code: Mapped[int | None] = mapped_column(Integer)
    log_state: Mapped[RunLogState | None] = mapped_column(str_enum(RunLogState))
    # Set only when a forced terminal fires, not on a natural report.
    status_reason: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    completed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    # MicroVM runs only: the guest CPU count billed over launched_at..stopped_at.
    vm_cpus: Mapped[int | None] = mapped_column(Integer)
    # MicroVM runs only: when the worker launched the VM (naive UTC).
    launched_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    # MicroVM runs only: when the worker first saw the run exited (naive UTC).
    stopped_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    total_job_count: Mapped[int | None] = mapped_column(Integer)
    jobs_finished: Mapped[int | None] = mapped_column(Integer)
    # The workflow's DAG, projected from the backend's `rulegraph` event.
    rulegraph: Mapped[Any | None] = mapped_column(JSON)
    # The workflow-level failure, distinct from a job's own `error_message`.
    error: Mapped[str | None] = mapped_column(Text)
    # True when a job-reported terminal run parsed no events, null until decided.
    telemetry_missing: Mapped[bool | None] = mapped_column(Boolean)
    # Event lines skipped, fields cut and events refused at the job row cap.
    telemetry_dropped: Mapped[int] = mapped_column(BigInteger, default=0)
    jobs: Mapped[list["RunJob"]] = relationship(
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="RunJob.snakemake_job_id",
    )
    log_segments: Mapped[list["RunLogSegment"]] = relationship(
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="RunLogSegment.seq",
    )
