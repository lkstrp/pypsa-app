"""Read-model schemas for the console API."""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 - pydantic needs it for the fields below
from typing import Any, Literal
from uuid import UUID  # noqa: TC003 - pydantic needs it for the field below

from pydantic import BaseModel, Field

from console.api.session_record import (  # noqa: TC001 - pydantic needs them
    Outcome,
    SessionRecord,
    Signal,
    Stage,
)
from console.evals.report import BatchManifest
from console.store.batches import BatchRecord, BatchState  # noqa: TC001 - pydantic
from console.store.sessions import Label  # noqa: TC001 - pydantic needs it


class SessionRow(BaseModel):
    """One row of the session list, from the session's stored record."""

    id: str
    name: str | None
    source: str
    user_hash: str | None
    stage: Stage | None
    outcome: Outcome
    signals: list[Signal]
    turns: int
    last_activity: datetime
    batch: str | None
    interview: str | None
    # True when an eval interview owns the session, so real-user views skip it.
    eval: bool


class SessionDetail(BaseModel):
    """A session's row, record and review state, plus whether the composer may act."""

    row: SessionRow
    record: SessionRecord
    can_act: bool
    in_queue: bool
    label: Label | None


class SpanNode(BaseModel):
    """One span in a trace's tree, nested by `parent_span_id`."""

    span_id: str
    parent_span_id: str | None
    name: str
    operation: str | None
    kind: int
    status_code: int
    start_ns: int
    end_ns: int
    duration_ms: float
    model: str | None
    tool_name: str | None
    agent_name: str | None
    input_tokens: int | None
    output_tokens: int | None
    children: list[SpanNode]


class PromptDocument(BaseModel):
    """The turn's first model request, reconstructed as a deterministic document."""

    session_id: str
    message_id: str
    span_id: str
    model: str | None
    instructions: str
    tools: list[str]
    text: str


class PromptDiff(BaseModel):
    """A unified diff of two `PromptDocument`s' `text`, empty when identical."""

    a: PromptDocument
    b: PromptDocument
    diff: str


class ArtifactsView(BaseModel):
    """The session's latest bundle, as YAML; None before any `write_bundle` call."""

    bundle: str | None


class RunRefView(BaseModel):
    """One run the session kicked off, from the conversation's run references."""

    run_id: str
    name: str | None
    turn_index: int


class ToolsetUse(BaseModel):
    """The tool-definitions set one model call carried, and whether it changed.

    `previous_hash` is the set of the same agent's call before, None on its first.
    """

    span_id: str
    turn_index: int
    agent: str | None
    hash: str | None
    previous_hash: str | None
    changed: bool


class ModelsResponse(BaseModel):
    """The app's assistant capability, folded from its version payload."""

    agent: str  # the app's agent capability state
    node_models: dict[str, str]
    agent_models: list[str]  # the app's catalogue, which an override may name


class SpanDetail(BaseModel):
    """One span's full detail: `SpanNode`'s fields minus `children`, plus raw data."""

    span_id: str
    parent_span_id: str | None
    name: str
    operation: str | None
    kind: int
    status_code: int
    start_ns: int
    end_ns: int
    duration_ms: float
    model: str | None
    tool_name: str | None
    agent_name: str | None
    input_tokens: int | None
    output_tokens: int | None
    session_id: str | None
    message_id: str | None
    trace_id: str
    status_message: str | None
    scope: str | None
    attributes: dict[str, Any]
    resource: dict[str, Any]


class Persona(BaseModel):
    """One packaged persona, as offered to the console's act-as-user UI."""

    key: str
    kind: str  # concept | app | network | study
    label: str  # "<kind>: <key> (<country>)", the pick list's line
    topic: str | None
    country: str | None
    slug: str | None
    opener: str
    has_followup: bool


class NewSessionRequest(BaseModel):
    """A console-initiated session, forwarded to the app almost verbatim."""

    project_id: UUID | None = None
    name: str | None = None
    model_overrides: dict[str, str] = {}
    instructions: str | None = None


class ComposeRequest(BaseModel):
    """One message to post as the acting user."""

    content: str = Field(min_length=1)


class SimReplyRequest(BaseModel):
    """Which persona should draft the next user reply."""

    persona: str


class BranchView(BaseModel):
    """One node of a persona's branch tree; a leaf carries its row's result."""

    point: str
    answer: str
    state: Literal["leaf", "cut", "infra"]
    name: str | None = None
    reason: str | None = None
    status: str | None = None
    passed: bool | None = None
    error: str | None = None
    session_id: str | None = None
    children: list[BranchView] = Field(default_factory=list)


class BatchBranches(BaseModel):
    """The branch tree of one persona's trial in a batch."""

    case_name: str
    trial_index: int
    tree: BranchView


class BatchRow(BaseModel):
    """One batch with the console's state columns and its manifest."""

    batch: str
    schedule_id: int | None
    state: BatchState
    reason: str | None
    exit_code: int | None
    stderr_tail: str | None
    aa: bool
    queued_at: datetime | None
    started_at: datetime
    finished_at: datetime | None
    manifest: BatchManifest | None


def batch_row(record: BatchRecord) -> BatchRow:
    """Return the response shape of a stored batch."""
    return BatchRow(
        **record.model_dump(exclude={"manifest"}),
        manifest=BatchManifest.model_validate_json(record.manifest),
    )
