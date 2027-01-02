"""The in-process shapes of a turn's input, never sent over the API."""

import posixpath
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pypsa_app.backend.workdir.record import is_record_dir
from runner.calls import MountPolicy

type Outcome = Literal["complete", "error", "cancelled", "interrupted"]


@dataclass(frozen=True, kw_only=True)
class ExecConfig:
    python: str
    timeout: int
    output_cap: int
    default_repo_url: str
    dryrun_timeout: int


@dataclass(frozen=True, kw_only=True)
class ProjectNetworkInfo:
    path: str
    name: str
    state: Literal["ready", "available"]


@dataclass(frozen=True, kw_only=True)
class ExecProject:
    """The project fields a call needs: where to run and which records to mount."""

    project_id: str
    workdir: str
    networks: list[ProjectNetworkInfo] = field(default_factory=list)

    def policy(self, *, workdir_readonly: bool) -> MountPolicy:
        """Return the mount policy for a call, record paths joined onto the workdir.

        Only a record on disk is mounted, as a mount on a missing one breaks the call.
        """
        records = (posixpath.join(self.workdir, n.path) for n in self.networks)
        return MountPolicy(
            readonly_paths=tuple(p for p in records if is_record_dir(Path(p))),
            workdir_readonly=workdir_readonly,
        )


@dataclass(frozen=True, kw_only=True)
class ModelConfig:
    model: str
    api_key: str | None = field(default=None, repr=False)
    base_url: str


@dataclass(frozen=True, kw_only=True)
class TextEntry:
    role: Literal["user", "assistant"]
    content: str


@dataclass(frozen=True, kw_only=True)
class RecordedEntry:
    messages: list[dict[str, Any]]


@dataclass(frozen=True, kw_only=True)
class SummaryEntry:
    """A condensed stand-in for the conversation before it."""

    content: str


type HistoryEntry = TextEntry | RecordedEntry | SummaryEntry


@dataclass(frozen=True, kw_only=True)
class Leftovers:
    """The workflow edits the open study found when it took the change stage."""

    # None when the check was not possible.
    paths: list[str] | None


@dataclass(frozen=True, kw_only=True)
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


@dataclass(frozen=True, kw_only=True)
class BackendInfo:
    """A compute backend the user may run on, as the model sees it."""

    name: str
    type: str
    # The backend a run lands on when the run tool names none.
    default: bool


@dataclass(frozen=True, kw_only=True)
class ArmedMonitor:
    id: str
    subject_id: str
    name: str
    started_at: str
    deadline: str | None = None


@dataclass(frozen=True, kw_only=True)
class MonitorContext:
    armed: list[ArmedMonitor] = field(default_factory=list)
    # One line per monitor settled since the last turn that no event message
    # carried (a cancelled or cleared watch, or one the evaluate phase fired
    # or expired whose delivery has not run yet).
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True, kw_only=True)
class TitlePlan:
    """The first title the agent proposes after a turn."""

    kind: Literal["first"] = "first"
    user_text: str
    name_project: bool = False
