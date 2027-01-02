"""Recipe and subject types: what a default figure is and what it is drawn over."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from collections.abc import Callable

    from knowledge import Knowledge
    from pypsa_app.backend.schemas.catalogue import RecordProfile, SkipReason
    from pypsa_app.backend.schemas.chart_inputs import FileDescription
    from pypsa_app.backend.schemas.charts import ChartDefinition

type SubjectKind = Literal["network", "run", "networks", "file"]


@dataclass(frozen=True)
class ComparedMember:
    """One member of a comparison: its record, labels and profile."""

    id: str
    label: str
    scenario: str | None
    horizon: str | None
    profile: RecordProfile


@dataclass(frozen=True)
class NetworkSubject:
    """One network, by path, with its profile."""

    path: str
    profile: RecordProfile


@dataclass(frozen=True)
class RunSubject:
    """The members of one run, none and `over_limit` when too many to read."""

    members: tuple[ComparedMember, ...]
    over_limit: bool = False


@dataclass(frozen=True)
class RunFolderSubject:
    """One run folder, with the knowledge of its model and a folder listing."""

    folder: str
    knowledge: Knowledge
    list_files: Callable[[str], list[str]]


@dataclass(frozen=True)
class FileSubject:
    """One project file, with the model's knowledge and ways to read around it."""

    path: str
    size: int | None
    knowledge: Knowledge
    list_files: Callable[[str], list[str]]
    describe: Callable[[], FileDescription]


@dataclass(frozen=True)
class NetworkSet:
    """A caller-picked set of networks."""

    paths: tuple[str, ...]


type Subject = NetworkSubject | RunSubject | NetworkSet


@dataclass(frozen=True)
class Recipe:
    """One default figure: its identity, what it answers and how it is built."""

    slug: str
    title: str
    role: str
    subject: SubjectKind
    build: Callable[[Any], ChartDefinition | SkipReason]
    first_look: bool = False
