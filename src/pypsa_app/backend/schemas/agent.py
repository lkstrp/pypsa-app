"""Agent chat schemas. Message parts are a discriminated union like report blocks."""

from datetime import datetime
from typing import Annotated, Any, Literal, Self, cast
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Discriminator,
    Field,
    GetJsonSchemaHandler,
    PositiveInt,
    SerializationInfo,
    SerializerFunctionWrapHandler,
    model_serializer,
    model_validator,
)
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema

from pypsa_app.backend.models import DEFAULT_SESSION_NAME, MessageStatus, RunStatus
from pypsa_app.backend.schemas.address import Address
from pypsa_app.backend.schemas.boards import ScopeKind
from pypsa_app.backend.schemas.charts import ChartDefinition
from pypsa_app.backend.schemas.common import ListMeta
from pypsa_app.backend.schemas.cost import CostBlock
from pypsa_app.backend.schemas.directive import definition_payload
from pypsa_app.backend.schemas.documents import DocumentKind
from pypsa_app.backend.schemas.feedback import COMMENT_MAX, FeedbackAssistantContext
from pypsa_app.backend.schemas.questions import AnswerPart, AskPart, QuestionAnswer
from pypsa_app.backend.schemas.study import BundleReview, ReviewFinding, Stage


class TextPart(BaseModel):
    type: Literal["text"]
    text: str = ""


class GraphNode(BaseModel):
    """A node of the context graph, as the user sees it."""

    id: str
    title: str | None


class CallTarget(BaseModel):
    """The node a tool call leads to."""

    edge: Literal["next", "spawn"]
    node: GraphNode


class ToolCallPart(BaseModel):
    type: Literal["tool-call"]
    id: str
    name: str
    args: dict[str, Any] = Field(default_factory=dict)
    summary: str = ""
    # Set on a subagent's own tool call: its agent name and the parent call id.
    agent: str | None = None
    parent_id: str | None = None
    target: CallTarget | None = None


class BranchReportPart(BaseModel):
    """What a side branch reported back to the call that spawned it."""

    type: Literal["branch-report"]
    call_id: str
    node: GraphNode
    outcome: Literal["reported", "declined", "failed"]
    summary: str
    # The branch was cut short, so its report covers only what it had found by then.
    partial: bool = False
    dry_run_ok: bool | None = None
    findings: list[ReviewFinding] = Field(default_factory=list)


class RunRefPart(BaseModel):
    type: Literal["run-ref"]
    run_id: UUID
    name: str


class ChangedFileEntry(BaseModel):
    """One touched file in a change card. Counts are null for binary files."""

    path: str
    status: str
    additions: int | None
    deletions: int | None


class CardTab(BaseModel):
    """A stage tab a turn opened, or moved to another section."""

    kind: str
    id: str
    action: Literal["opened", "switched"]


class CardRun(BaseModel):
    run_id: UUID
    name: str


class CardDocument(BaseModel):
    document_id: UUID
    kind: DocumentKind
    title: str
    action: Literal["created", "edited"]


class CardUndone(BaseModel):
    """What undoing the turn did, kept on its card."""

    stopped_runs: list[UUID] = []
    kept_runs: list[UUID] = []
    # Documents and files changed since the turn, which undo leaves as they are.
    kept_documents: list[UUID] = []
    # The turn's documents that are gone, by the undo or deleted before it.
    deleted_documents: list[UUID] = []
    kept_files: list[str] = []
    study_steps: list[str] = []
    restored_files: int = 0


class ChangeCardPart(BaseModel):
    """What a turn changed: workflow files, surfaces, runs, documents, study steps.

    Live while the turn runs, final once it settles. The tree SHAs are null for
    a turn without workdir changes. ``restorable`` is true only when
    ``from_tree`` is the snapshot taken as the turn started: any older base
    also holds edits that are not the turn's, so Undo leaves the files.
    ``undoable`` is true on a settled turn's own card, never on a live one or
    on the copy a fork carries, whose row has no record to undo.
    """

    type: Literal["change-card"]
    files: list[ChangedFileEntry]
    from_tree: str | None = None
    to_tree: str | None = None
    restorable: bool = False
    tabs: list[CardTab] = []
    runs: list[CardRun] = []
    documents: list[CardDocument] = []
    study_steps: list[str] = []
    live: bool = False
    undoable: bool = False
    undone: CardUndone | None = None


class ChartPart(BaseModel):
    """A chart a turn created: its definition, drawn live in chat."""

    type: Literal["chart"]
    project_id: UUID
    definition: ChartDefinition
    title: str
    chart_id: str | None = None

    @model_serializer(mode="wrap")
    def _dump(
        self, handler: SerializerFunctionWrapHandler, info: SerializationInfo
    ) -> dict[str, Any]:
        """Dump the definition's `query` and `marks` as set."""
        dumped: dict[str, Any] = handler(self)
        mode: Literal["json", "python"] = "python" if info.mode == "python" else "json"
        dumped["definition"] = definition_payload(self.definition, mode)
        return dumped

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        """Keep the model's schema, not the serializer's `dict` return annotation."""
        plain = {k: v for k, v in core_schema.items() if k != "serialization"}
        return handler(cast("CoreSchema", plain))


class DocumentRefPart(BaseModel):
    """A write to a document, rendered as a row of the turn card linking it."""

    type: Literal["document-ref"]
    document_id: UUID
    kind: DocumentKind
    name: str
    # The version the write saved; the client matches it to the document's own.
    version: int


class ChartRefPart(BaseModel):
    """A figure the agent placed on a board, rendered as a turn card row opening it."""

    type: Literal["chart-ref"]
    project_id: UUID
    address: Address
    title: str
    gist: str | None = None
    # The chart document behind the figure, None for a catalogue default.
    document_id: UUID | None = None


class CompactionPart(BaseModel):
    """Marks the turn that compacted the history. The summary stays on the row."""

    type: Literal["compaction"]


STAGE_KIND_PATTERN = r"^[a-z][a-z-]{0,31}$"
STAGE_SECTION_PATTERN = r"^[a-z][a-z-]{0,31}$"
STAGE_ITEM_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$"


class StageSurface(BaseModel):
    # Open-ended, as the frontend may add kinds the backend has not seen.
    kind: str = Field(pattern=STAGE_KIND_PATTERN)
    id: str = Field(max_length=1024)


class StageTab(StageSurface):
    section: str | None = Field(default=None, pattern=STAGE_SECTION_PATTERN)
    item: str | None = Field(default=None, pattern=STAGE_ITEM_PATTERN)
    pinned: bool = False
    by_assistant: bool = False


class StagePane(BaseModel):
    type: Literal["pane"]
    tabs: list[StageTab] = Field(min_length=1, max_length=50)
    active: int = Field(ge=0)


MAX_STAGE_PANES = 3


class StageChild(BaseModel):
    node: StagePane
    size: int = Field(ge=1, le=100)


class StageSplit(BaseModel):
    """The row of groups, one pane each."""

    type: Literal["split"]
    dir: Literal["h"]
    children: list[StageChild] = Field(min_length=2, max_length=MAX_STAGE_PANES)


StageNode = Annotated[StagePane | StageSplit, Discriminator("type")]


class LayoutPane(BaseModel):
    type: Literal["pane"]
    tabs: list[StageSurface] = Field(min_length=1)
    active: int = Field(ge=0)


class LayoutChild(BaseModel):
    node: "LayoutNode"
    size: int = Field(ge=1, le=100)


class LayoutSplit(BaseModel):
    type: Literal["split"]
    dir: Literal["h", "v"]
    children: list[LayoutChild] = Field(min_length=2, max_length=4)


LayoutNode = Annotated[LayoutPane | LayoutSplit, Discriminator("type")]

LayoutChild.model_rebuild()
LayoutSplit.model_rebuild()


class LayoutAdd(BaseModel):
    """A surface the turn opened in the main or side group."""

    surface: StageSurface
    slot: Literal["main", "side"]
    # The shown surface of the group it opens in, None for a new first group.
    anchor: StageSurface | None = None
    # The section and figure the tab opens at, None leaves the tab as it is.
    section: str | None = None
    item: str | None = None


class LayoutPart(BaseModel):
    """The stage the assistant wants.

    `adds` lists what the turn opened, so the browser can apply it without
    replacing the user's layout.
    """

    type: Literal["layout"]
    layout: LayoutNode
    adds: list[LayoutAdd]


class FeedbackDraftPart(BaseModel):
    """A report the assistant drafted. Only the user's click sends it.

    `id` is the card's identity, since parts carry none of their own.
    """

    type: Literal["feedback-draft"]
    id: str
    kind: Literal["bug", "idea", "other"]
    comment: str = Field(min_length=1, max_length=COMMENT_MAX)
    context: FeedbackAssistantContext


MessagePart = Annotated[
    TextPart
    | ToolCallPart
    | RunRefPart
    | ChangeCardPart
    | ChartPart
    | DocumentRefPart
    | ChartRefPart
    | CompactionPart
    | LayoutPart
    | AskPart
    | AnswerPart
    | FeedbackDraftPart
    | BranchReportPart,
    Field(discriminator="type"),
]


class AgentMessageParts(BaseModel):
    """Everything one message displays. Versioned, a stored blob outlives this code."""

    version: Literal[1] = 1
    parts: list[MessagePart] = Field(default_factory=list)


# "event" is a system-injected turn (e.g. a resume payload), fed to the model as user.
MessageRole = Literal["user", "assistant", "event"]


MonitorKindName = Literal["run"]
MonitorStateName = Literal["armed", "fired", "expired", "cleared"]


class MonitorResponse(BaseModel):
    """One armed or settled watch over a run."""

    id: UUID
    kind: MonitorKindName
    subject_id: UUID
    name: str
    state: MonitorStateName
    started_at: datetime
    # Null while armed, stamped once fired/expired/cleared. The client's own
    # one-minute polling backoff for a pending (settled, undelivered) monitor
    # is measured from here.
    settled_at: datetime | None = None
    # Set for a run-kind monitor, null for a task-kind one or a run-kind one
    # whose subject no longer exists (the outer join in active_monitors).
    run_status: RunStatus | None = None


type FailureKind = Literal["budget", "provider", "timeout", "refused", "workdir"]


class MessageFailure(BaseModel):
    """Why a reply settled in error, as the row's ``failure`` column stores it."""

    kind: FailureKind
    message: str
    status: int | None = None


class SessionFields(BaseModel):
    """What a session says about itself, the body of a ``session`` frame."""

    name: str


class AgentSessionSummary(BaseModel):
    """One session as a listing sees it."""

    id: UUID
    name: str
    project_id: UUID
    # The model each graph node runs on for this session, resolved and read-only.
    node_models: dict[str, str]
    # Set on a forked session, null otherwise.
    parent_session_id: UUID | None = None
    parent_message_id: UUID | None = None
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class AgentSessionCreate(BaseModel):
    """A session always names its project explicitly."""

    name: str = Field(default=DEFAULT_SESSION_NAME, min_length=1, max_length=255)
    # Node id to catalogue id. Empty runs every node on its tier's model.
    model_overrides: dict[str, str] = Field(default_factory=dict)
    project_id: UUID


class AgentSessionUpdate(BaseModel):
    """Only the name changes.

    A session's project is fixed at creation, and a null ``name`` is a no-op.
    """

    name: str | None = Field(default=None, min_length=1, max_length=255, pattern=r"\S")

    model_config = ConfigDict(extra="forbid")


class AgentSessionAdminResponse(AgentSessionSummary):
    """One session as the admin listing sees it, identity and placement, no messages."""

    user_id: UUID
    created_at: datetime


class AgentSessionListResponse(BaseModel):
    data: list[AgentSessionAdminResponse]
    meta: ListMeta


class MessageStep(BaseModel):
    """The graph step a message belongs to."""

    id: str
    node: GraphNode
    # The titled node the step works towards, null when there is none.
    next: GraphNode | None


class AgentMessageResponse(BaseModel):
    id: UUID
    role: MessageRole
    # On a reply, the prompt row it answers, shared by regenerated versions.
    prompt_id: UUID | None = None
    parts: AgentMessageParts
    status: MessageStatus
    # Set at settle on a reply that failed, null on every other row.
    failure: MessageFailure | None = None
    # The session log id of the last live frame folded into ``parts``.
    parts_seq: str
    # False on a superseded regenerated reply.
    active: bool
    created_at: datetime
    # Set when the row moved out of "streaming" into a terminal status. Null
    # for a row created already complete, where created_at suffices.
    completed_at: datetime | None = None
    # Null until the turn reports usage.
    input_tokens: int | None = None
    output_tokens: int | None = None
    # Null until the turn reports usage, or if the provider reported none.
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    # Set only on the session's last reply when its prompt has two or more
    # completed versions: this row's 1-based place among them, and their count.
    version_index: int | None = None
    version_count: int | None = None
    # Micro-units the turn cost, null when nothing is priced or it has no usage rows.
    cost: int | None = None
    step: MessageStep | None = None

    model_config = ConfigDict(from_attributes=True)


class AgentSessionView(SessionFields):
    """One session in full: its fields, monitors, messages and the log head."""

    id: UUID
    project_id: UUID
    parent_session_id: UUID | None = None
    parent_message_id: UUID | None = None
    created_at: datetime
    updated_at: datetime
    # Set by the service, not the ORM, so it cannot collide with ``monitor_rows``.
    monitors: list[MonitorResponse] = Field(default_factory=list)
    # The active rows, the open one included.
    messages: list[AgentMessageResponse] = Field(default_factory=list)
    # The ledger's spend on the session's messages.
    cost: CostBlock
    # The model each graph node runs on for this session, resolved and read-only.
    node_models: dict[str, str]
    # The session log's head when the view was read: the stream starts after it.
    seq: str
    # Input plus output tokens over all the session's messages, null if none report any.
    total_tokens: int | None = None

    model_config = ConfigDict(from_attributes=True)


class StudyView(BaseModel):
    """The open study as the chat pane shows it: bundle, and its stored review."""

    id: UUID
    stage: Stage
    specs: dict[str, Any]
    bundle: dict[str, Any] | None
    review: BundleReview | None
    # The review is of the bundle as it stands now.
    review_current: bool


class SessionStudyResponse(BaseModel):
    study: StudyView | None


MAX_STAGE_TABS = 50
FULL = 100


def _whole_percents(sizes: list[int]) -> list[int]:
    """Rescale to whole percents summing to 100, largest remainder, each at least 1."""
    total = sum(sizes)
    exact = [s * FULL / total for s in sizes]
    out = [max(1, int(x)) for x in exact]
    order = sorted(range(len(sizes)), key=lambda i: (int(exact[i]) - exact[i], i))
    i = 0
    while sum(out) < FULL:
        out[order[i % len(order)]] += 1
        i += 1
    while sum(out) > FULL:
        j = max(range(len(out)), key=lambda k: (out[k], -k))
        out[j] -= 1
    return out


def flat_groups(node: StageNode) -> list[tuple[StagePane, int]]:
    """Each group of the row with its size in whole percents.

    A repeated surface keeps its first place and a group left empty drops.
    """
    raw = (
        [(node, FULL)]
        if node.type == "pane"
        else [(c.node, c.size) for c in node.children]
    )
    seen: set[tuple[str, str]] = set()
    groups: list[tuple[StagePane, int]] = []
    for group, size in raw:
        shown = group.tabs[min(group.active, len(group.tabs) - 1)]
        kept = [t for t in group.tabs if (t.kind, t.id) not in seen]
        seen.update((t.kind, t.id) for t in kept)
        if not kept:
            continue
        active = next((i for i, t in enumerate(kept) if t is shown), 0)
        groups.append((group.model_copy(update={"tabs": kept, "active": active}), size))
    sizes = _whole_percents([s for _, s in groups]) if groups else []
    return list(zip((g for g, _ in groups), sizes, strict=True))


class MessageContext(BaseModel):
    """The stage the user had on screen when sending a message."""

    stage: StageNode | None = None
    # 1-based position of the last-used group, left to right.
    focused: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def _stage_is_bounded(self) -> Self:
        if self.stage is None:
            return self
        groups = flat_groups(self.stage)
        if sum(len(g.tabs) for g, _ in groups) > MAX_STAGE_TABS:
            msg = f"a stage has at most {MAX_STAGE_TABS} tabs"
            raise ValueError(msg)
        if len(groups) == 1:
            self.stage = groups[0][0]
        else:
            self.stage = StageSplit(
                type="split",
                dir="h",
                children=[StageChild(node=g, size=size) for g, size in groups],
            )
        return self


class AgentMessageCreate(BaseModel):
    content: str = Field(max_length=32_000)
    context: MessageContext | None = None
    answers: list[QuestionAnswer] = Field(default_factory=list)


class TurnStartedResponse(BaseModel):
    message_id: UUID


class TurnUndoResponse(BaseModel):
    undone: CardUndone


class AgentCancelResponse(BaseModel):
    cancelled: bool


class ActiveVersionRequest(BaseModel):
    # 1-based position among the last reply's completed versions, oldest first.
    index: int = Field(ge=1)


class ChatChartRef(BaseModel):
    """A chart of this chat, by the `chart_id` its create_chart result carried."""

    surface: Literal["chat"]
    chart: str


class BoardChartRef(BaseModel):
    """A figure on a board, by slug or entry id."""

    surface: Literal["board"]
    board: ScopeKind
    scope: str
    entry: str


class ReportChartRef(BaseModel):
    """A chart of a report: its slug and the 1-based place among its `::chart` lines."""

    surface: Literal["report"]
    report: str
    chart: PositiveInt


ChartRef = Annotated[
    ChatChartRef | BoardChartRef | ReportChartRef, Discriminator("surface")
]
