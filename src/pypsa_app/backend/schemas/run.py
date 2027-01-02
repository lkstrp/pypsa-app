"""Run response schemas."""

import uuid
from datetime import datetime
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from pypsa_app.backend.models import (
    ProjectRole,
    RunDelivery,
    RunJobCache,
    RunJobCauseClass,
    RunJobStatus,
    RunLogState,
    RunStatus,
    RunTransfer,
)
from pypsa_app.backend.schemas.backend import BackendPublicResponse
from pypsa_app.backend.schemas.common import ListMeta
from pypsa_app.backend.schemas.cost import CostBlock
from pypsa_app.backend.schemas.limits import Items, PathText


class RunCreate(BaseModel):
    """POST /runs request body."""

    project_id: uuid.UUID = Field(
        ...,
        description="Project the run belongs to and executes inside.",
    )
    configfile: PathText | None = Field(
        default=None,
        description="Path to a Snakemake config file in the workflow repo.",
    )
    snakemake_args: Items[Annotated[str, Field(max_length=1_000)]] | None = Field(
        default=None,
        description=(
            "Additional snakemake arguments appended to the backend's execution "
            "defaults. No need to pass own execution defaults like `--cores` or "
            "`--profile`."
        ),
    )
    backend_id: uuid.UUID | None = Field(
        default=None,
        description=(
            "Compute backend that executes this run. "
            "Required when more than one backend is active."
        ),
    )


class RunSummary(BaseModel):
    """Lightweight run representation for list endpoints."""

    id: uuid.UUID
    status: RunStatus
    # Set when the run was started by a study, with a bundle or without.
    study_id: uuid.UUID | None = None
    project_id: uuid.UUID
    # The caller's role on the run's project, stamped by the route/service
    # that resolved it rather than recomputed from a raw project_id.
    effective_role: ProjectRole
    # The ledger's compute and exec spend on the run.
    cost: CostBlock
    # Set when an agent turn created the run, so the run links back to its chat.
    agent_session_id: uuid.UUID | None = None
    backend: BackendPublicResponse
    created_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None
    workflow: str
    configfile: str | None = None
    git_sha: str | None = None
    total_job_count: int | None = None
    jobs_finished: int | None = None
    exit_code: int | None = None
    # Set only when a forced terminal fires, null for a run that ended
    # through its own natural report.
    status_reason: str | None = None
    # True when a job-reported terminal run emitted no events, null until decided.
    telemetry_missing: bool | None = None
    # Where the console log stands, null before its first byte.
    log_state: RunLogState | None = None
    # Whether a config snapshot was captured. The content is served separately.
    has_config_snapshot: bool = False
    # A cancel was requested and the worker has not settled the run yet.
    cancelling: bool = False
    # Whether the run's changes are in the project, ``none`` for a run with nothing
    # to deliver.
    delivery: RunDelivery
    transfer: RunTransfer | None = None
    # Cancelled because the wallet ran out, so clients need not match prose.
    cancelled_for_budget: bool = False
    # Whether the requesting user has an ARMED monitor on this run, stamped
    # by the route/service that resolved it, never read off the ORM row.
    monitored: bool = False


class ConsoleLine(BaseModel):
    """One console line with the Snakemake job it belongs to, if any.

    ``n`` counts from 1 per console; ``error`` marks every line of an
    ``Error in rule`` block.
    """

    n: int
    text: str
    job: int | None
    error: bool


class RunJobFailure(BaseModel):
    """Summary of a run's earliest failed job, surfaced on ``RunResponse``.

    ``from_attributes`` so it validates straight off a ``RunJob`` ORM row
    (``record.earliest_failed_job``'s return type), field-for-field the same names as
    ``RunJobResponse``.
    """

    model_config = ConfigDict(from_attributes=True)

    snakemake_job_id: int
    rule: str
    wildcards: dict[str, Any] | None = None
    error_message: str | None = None
    traceback: str | None = None
    log_path: str | None = None
    scheduler_job_id: str | None = None
    cause_class: RunJobCauseClass | None = None
    cause: str | None = None


class JobEdge(BaseModel):
    """An input edge: the producing job and the file that joins them."""

    job: int
    path: str


class RunJobResponse(BaseModel):
    """One ``run_jobs`` row, everything but its own and its run's id."""

    model_config = ConfigDict(from_attributes=True)

    snakemake_job_id: int
    rule: str
    wildcards: dict[str, Any] | None = None
    resources: dict[str, Any] | None = None
    threads: int | None = None
    status: RunJobStatus
    started_at: datetime | None = None
    finished_at: datetime | None = None
    shellcmd: str | None = None
    log_path: str | None = None
    benchmark_path: str | None = None
    error_message: str | None = None
    traceback: str | None = None
    wall_seconds: float | None = None
    max_rss_mb: float | None = None
    cpu_seconds: float | None = None
    io_in_mb: float | None = None
    io_out_mb: float | None = None
    cache: RunJobCache | None = None
    reason: str | None = None
    scheduler_job_id: str | None = None
    cause_class: RunJobCauseClass | None = None
    cause: str | None = None
    upstream: list[int] = Field(default_factory=list)
    inputs: list[str] = Field(default_factory=list)
    outputs: list[str] = Field(default_factory=list)
    upstream_edges: list[JobEdge] = Field(default_factory=list)

    @field_validator("inputs", "outputs", mode="before")
    @classmethod
    def _null_row_list_is_empty(cls, value: Any) -> Any:
        return [] if value is None else value


class RuleAggregate(BaseModel):
    """Per-rule roll-up of a run's job rows."""

    rule: str
    jobs: int
    completed: int
    failed: int
    wall_max_seconds: float | None = None
    wall_total_seconds: float | None = None
    peak_rss_mb: float | None = None
    cpu_seconds: float | None = None
    mem_mb_requested_max: float | None = None
    cached: int


class RunJobsResponse(BaseModel):
    """``GET /runs/{run_id}/jobs`` payload: rows, per-rule aggregates, DAG."""

    jobs: list[RunJobResponse]
    rules: list[RuleAggregate]
    rulegraph: Any | None = None
    graph_truncated: bool = False


class RunWork(BaseModel):
    """What a run did, derived from its job rows."""

    # The run succeeded without any job to execute.
    up_to_date: bool
    # Completed jobs that were not served from the cache.
    jobs_computed: int
    cache_hits: int


class RunResponse(RunSummary):
    """Full run detail returned by the API."""

    # Summed compute and exec core-seconds from the ledger, null without usage rows.
    core_seconds: float | None = None
    snakemake_args: list[str] | None = None
    keep: list[str] = []
    # The workflow-level failure message, null unless the run's `error` event fired.
    error: str | None = None
    # Event lines skipped, fields cut and events refused at the job row cap, so above 0
    # the job list may be incomplete.
    telemetry_dropped: int = 0
    # The run's earliest failed job, null for a run with no FAILED job row.
    failed_job: RunJobFailure | None = None
    # Paths the merge of this run's publication had to settle: where the run and the
    # project both changed a path the run's edit won and a deletion by the run kept
    # the project's change; a link whose target the merge removed was dropped. Null
    # while the run has no version, empty without any.
    publish_conflicts: list[str] | None = None
    # Null when the run sent no folder or its delivery has not settled, empty when
    # every file was applied.
    files_not_applied: list[str] | None = None
    # What the user should know about bringing the run's files back.
    delivery_note: str | None = None
    # The folder under results/ the run writes, null when none can be derived.
    run_folder: str | None = None
    work: RunWork


class RunInputFile(BaseModel):
    """A data file the run found in the workdir, outside git."""

    model_config = ConfigDict(from_attributes=True)

    path: str
    size: int | None
    hash: str | None
    # Why the file could not be hashed, then size and hash are null.
    reason: str | None


class RunInputsResponse(BaseModel):
    """One page of a run's inputs, ``total`` and ``total_size`` cover all of them."""

    items: list[RunInputFile]
    total: int
    total_size: int


class ConfigDeviation(BaseModel):
    """One config leaf whose effective value differs from the workflow default."""

    path: str
    default: Any | None = None
    current: Any | None = None


class ConfigDeviationsResponse(BaseModel):
    """Semantic config diff. Knobs the run or the live checkout changes vs defaults."""

    base_sha: str
    configfile: str
    default_config_path: str
    deviations: list[ConfigDeviation]


class RunListMeta(ListMeta):
    """Extended pagination meta with run-specific filter options."""

    statuses: list[str] | None = None
    workflows: list[str] | None = None
    configfiles: list[str] | None = None
    backends: list[BackendPublicResponse] | None = None


class RunListResponse(BaseModel):
    data: list[RunSummary]
    meta: RunListMeta
