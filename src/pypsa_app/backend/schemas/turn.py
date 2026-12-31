"""Turn shapes the turn input carries in process, not a wire request."""

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from pypsa_app.backend.schemas.exec import ExecProject

type Outcome = Literal["complete", "error", "cancelled", "interrupted"]


class ModelConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str
    api_key: str | None = Field(default=None, repr=False)
    base_url: str


class TextEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["text"] = "text"
    role: Literal["user", "assistant"]
    content: str


class RecordedEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["recorded"] = "recorded"
    messages: list[dict[str, Any]]


class SummaryEntry(BaseModel):
    """A condensed stand-in for the conversation before it."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["summary"] = "summary"
    content: str


HistoryEntry = Annotated[
    TextEntry | RecordedEntry | SummaryEntry, Field(discriminator="kind")
]


class Leftovers(BaseModel):
    """The workflow edits the open study found when it took the change stage."""

    model_config = ConfigDict(extra="forbid")

    # None when the check was not possible.
    paths: list[str] | None


class ProjectDirInfo(ExecProject):
    # `plain` is a registered folder without git or without a commit, `empty` an
    # app-owned project without a source.
    folder_kind: Literal["checkout", "plain", "empty"] = "empty"
    # A `plain` folder below a repository's root.
    inside_repository: bool = False
    workflow_url: str | None = None
    # The registry model the project is bound to, `None` for an unbound project.
    model_id: str | None = None
    # A template-bound project's source state, None outside the template scheme.
    source_state: Literal["unfilled", "filled"] | None = None
    # The commit the binding pinned.
    workflow_sha: str | None = None
    # Why the project can get no workflow source, None when it has one.
    no_source: str | None = None
    # The open study's key vocabulary and settled specs, None without one.
    specs_block: str | None = None
    # Whether the study takes the change path, set on `study_scope` only.
    change_path: bool | None = None
    # Set on `study_change` only.
    leftovers: Leftovers | None = None


class BackendInfo(BaseModel):
    """A compute backend the user may run on, as the model sees it."""

    model_config = ConfigDict(extra="forbid")

    name: str
    type: str
    # The backend a run lands on when the run tool names none.
    default: bool


class ArmedMonitor(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    subject_id: str
    name: str
    started_at: str
    deadline: str | None = None


class MonitorContext(BaseModel):
    model_config = ConfigDict(extra="forbid")

    armed: list[ArmedMonitor] = Field(default_factory=list)
    # One line per monitor settled since the last turn that no event message
    # carried (a cancelled or cleared watch, or one the evaluate phase fired
    # or expired whose delivery has not run yet).
    notes: list[str] = Field(default_factory=list)


class TitlePlan(BaseModel):
    """The first title the agent proposes after a turn."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["first"] = "first"
    user_text: str
    name_project: bool = False
