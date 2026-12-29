"""Result shapes the agent's session actions and tools return."""

from datetime import datetime
from typing import Any, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, computed_field

from pypsa_app.backend.models import RunStatus
from pypsa_app.backend.schemas.directive import report_ref, run_ref
from pypsa_app.backend.schemas.documents import DocumentKind, DocumentResponse
from pypsa_app.backend.schemas.run import RunJobFailure


class AgentDocument(BaseModel):
    """A document as the agent reads it: `version` is what a save is made from."""

    document_id: UUID
    kind: DocumentKind
    name: str
    slug: str | None = None
    # `<kind>:<id>@<version>`, the version this result shows.
    address: str
    version: int
    body: dict[str, Any]

    @computed_field
    @property
    def ref(self) -> str | None:
        return report_ref(self.document_id) if self.kind == "report" else None

    @classmethod
    def from_response(cls, document: DocumentResponse) -> Self:
        return cls(
            document_id=document.id,
            kind=document.kind,
            name=document.name,
            slug=document.slug,
            address=f"{document.address}@{document.version.number}",
            version=document.version.number,
            body=document.body.model_dump(mode="json"),
        )


class AgentDocumentListItem(BaseModel):
    address: str
    kind: DocumentKind
    name: str
    slug: str | None = None
    version: int
    updated_at: datetime
    # A report's first markdown heading, null for one without.
    heading: str | None = None


class AgentDocumentList(BaseModel):
    documents: list[AgentDocumentListItem]


class AgentRunCreatedResponse(BaseModel):
    run_id: UUID
    status: str
    name: str
    monitor_id: UUID

    @computed_field
    @property
    def ref(self) -> str:
        return run_ref(self.run_id)


class AgentRunCancelResponse(BaseModel):
    run_id: UUID
    status: str
    # False when the run had already settled.
    cancelled: bool
    # True when a worker holds the run, so only the cancel flag is set.
    cancelling: bool


class AgentRunJob(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    snakemake_job_id: int
    rule: str
    wildcards: dict[str, Any] | None = None
    status: str
    started_at: datetime | None = None
    finished_at: datetime | None = None


class AgentRunStatusResponse(BaseModel):
    run_id: UUID
    status: str
    # A cancel is requested and the worker has not settled the run yet.
    cancelling: bool
    # The config the run was dispatched with, so a caller can re-validate it.
    configfile: str | None = None
    # The commit the run is of.
    git_sha: str | None = None
    exit_code: int | None = None
    jobs_finished: int | None = None
    total_job_count: int | None = None
    completed_at: datetime | None = None
    # Set only when a forced terminal fires, null for a run that ended
    # through its own natural report.
    status_reason: str | None = None
    # True for a job-reported terminal run that emitted no events at all.
    telemetry_missing: bool | None = None
    files_not_applied: list[str] | None = Field(
        default=None,
        description=(
            "Files that changed in the project folder while the run was going. The "
            "app kept the local version of each. Null when the run sent no folder "
            "or its files are not delivered. Capped, `files_not_applied_count` has "
            "the full number."
        ),
    )
    files_not_applied_count: int | None = None
    delivery_note: str | None = Field(
        default=None,
        description="What to know about bringing the run's files back to the folder.",
    )
    # The first failure's exception line, null unless the run's `error` event fired.
    error: str | None = None
    # The run's earliest failed job, null for a run with no FAILED job row.
    failed_job: RunJobFailure | None = None
    # Every failed job, earliest first, with its exception and traceback,
    # capped in count and traceback size.
    failed_jobs: list[RunJobFailure] = Field(default_factory=list)
    # Jobs executing now, then the last few finished ones, newest first.
    running_jobs: list[AgentRunJob] = Field(default_factory=list)
    recent_jobs: list[AgentRunJob] = Field(default_factory=list)
    # Last `log_lines` console lines, null when none were asked for.
    log_tail: str | None = None
    # Null when no job was asked for, "" when it has no lines.
    job_log: str | None = None
    # False for a UI-started run or one another session dispatched.
    dispatched_by_session: bool

    @computed_field
    @property
    def ref(self) -> str:
        return run_ref(self.run_id)


class AgentLiveRunResponse(BaseModel):
    """The run currently blocking workdir writes, all null when idle."""

    run_id: UUID | None
    status: str | None
    name: str | None
    cancellable: bool


class AgentBackendCreatedResponse(BaseModel):
    """The entry written, and whether the cluster's Snakemake profile was found."""

    name: str
    entry: str
    profile_found: bool
    profile_hint: str | None


class AgentBundleSubmitResponse(BaseModel):
    """Where a submitted bundle run landed and what it will build."""

    run_id: UUID
    name: str
    status: RunStatus
    configfile: str
    targets: list[str]
    monitor_id: UUID

    @computed_field
    @property
    def ref(self) -> str:
        return run_ref(self.run_id)
