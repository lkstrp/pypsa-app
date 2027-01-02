"""The board kinds: what each one opens and how it checks a figure placed on it."""

from __future__ import annotations

import functools
import json
import uuid
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, NamedTuple, Protocol

from sqlalchemy import select

from pypsa_app.backend.errors import (
    NetworkConvertingError,
    NotFoundError,
    UnprocessableError,
)
from pypsa_app.backend.models import Run
from pypsa_app.backend.schemas.chart_inputs import normalized_path
from pypsa_app.backend.schemas.charts import CompareChart
from pypsa_app.backend.services.boards.compare import run_members
from pypsa_app.backend.services.charts.bind import bind, bind_all
from pypsa_app.backend.services.charts.inputs.describe import described
from pypsa_app.backend.services.charts.lint import refuse_unmatched_patch
from pypsa_app.backend.services.charts.profile import (
    network_catalogue,
    record_profile,
)
from pypsa_app.backend.services.charts.recipes import (
    FileSubject,
    RunFolderSubject,
    RunSubject,
    file_outcomes,
    outcomes,
    run_folder_outcomes,
)
from pypsa_app.backend.services.charts.registry import binding_of
from pypsa_app.backend.services.charts.render import (
    render_chart_response,
    render_file_response,
)
from pypsa_app.backend.services.networks.records import (
    network_name,
    open_networks,
    optional_network,
    require_network,
)
from pypsa_app.backend.services.networks.scan import scan
from pypsa_app.backend.services.projects import files
from pypsa_app.backend.services.runs.live import run_label
from pypsa_app.backend.workdir.record import record_version
from pypsa_app.backend.workdir.tree import resolve_workdir_file
from pypsa_app.backend.workflows.profile import knowledge_for

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.boards import PlaceDefinition, ScopeKind
    from pypsa_app.backend.schemas.catalogue import CatalogueEntry
    from pypsa_app.backend.schemas.chart_inputs import FileDescription
    from pypsa_app.backend.schemas.charts import ChartDefinition
    from pypsa_app.backend.services.access.policy import Access

__all__ = [
    "KINDS",
    "BoardKind",
    "Scope",
    "View",
    "board_name",
    "open_compare",
    "project_run",
]


class Scope(Protocol):
    """The part of an open board a kind's check reads."""

    db: Session
    scope_id: str


class View(NamedTuple):
    """What a kind shows for one scope: its figures, name and own version."""

    scope_id: str
    name: str
    outcomes: list[CatalogueEntry]
    own_version: Callable[[], str]


@dataclass(frozen=True)
class BoardKind:
    """One board kind: how it opens a scope and checks a figure placed on it.

    The check's label names the figure in a refusal.
    """

    name: ScopeKind
    open: Callable[[Session, Access, str], View]
    check_item: Callable[[Scope, Access, str, PlaceDefinition], None]


def project_run(db: Session, project: Project, scope_id: str) -> Run:
    """Return the project's run with this uuid, else `NotFoundError`."""
    try:
        run_uuid = uuid.UUID(scope_id)
    except ValueError:
        msg = f"Run {scope_id!r} not found."
        raise NotFoundError(msg) from None
    run = db.scalar(select(Run).where(Run.id == run_uuid, Run.project_id == project.id))
    if run is None:
        msg = f"Run {scope_id!r} not found."
        raise NotFoundError(msg)
    return run


def board_name(db: Session, project: Project, kind: ScopeKind, scope_id: str) -> str:
    """Return the name the board shows, its scope id when the scope is gone."""
    try:
        if kind == "results":
            path = normalized_path(scope_id)
            return network_name(require_network(project, path), path)
        if kind == "compare":
            return run_label(project_run(db, project, scope_id))
        if kind == "figure":
            return PurePosixPath(scope_id).name
    except NotFoundError:
        pass
    return scope_id


def _opened(db: Session, project: Project, paths: Sequence[str]) -> list[Path]:
    """`open_networks` for a board, which a caller may reach holding a write lock."""
    found = [optional_network(project, path) for path in paths]
    records = [record for record in found if record is not None]
    if len(records) == len(paths):
        return records
    # The ask commits on its own session, which an open write would block.
    db.rollback()
    open_networks(db, project, paths)
    # Converted meanwhile, but the caller's locks and writes are gone: retry.
    raise NetworkConvertingError(paths[0])


def _open_results(db: Session, access: Access, scope_id: str) -> View:
    path = normalized_path(scope_id)
    [record] = _opened(db, access.project, [path])
    return View(
        path,
        network_name(record, path),
        network_catalogue(record, path).entries,
        lambda: record_version(record),
    )


def open_compare(
    db: Session,
    access: Access,
    scope_id: str,
    subject: RunSubject | None = None,
) -> View:
    """Open a run's Compare board, from `subject` when already resolved."""
    run = project_run(db, access.project, scope_id)
    found = run_members(db, access.project, run) if subject is None else subject
    return View(
        str(run.id),
        run_label(run),
        outcomes(found),
        lambda: _members_version(access.project, [m.id for m in found.members]),
    )


def _open_inputs(db: Session, access: Access, scope_id: str) -> View:
    """Open the Inputs board of the run folder `scope_id`."""
    project = access.project
    folder = normalized_path(scope_id)
    posix = PurePosixPath(folder)
    safe = posix.parts and not posix.is_absolute() and ".." not in posix.parts

    if safe:
        subject = RunFolderSubject(
            folder,
            knowledge_for(project.model_id),
            functools.partial(files.file_names, project),
        )
        entries, present = run_folder_outcomes(subject)
    else:
        entries, present = [], False
    drawn = [e.definition for e in entries if e.definition is not None]
    if not present and (not safe or folder not in _run_folders(db, project)):
        msg = f"Run {scope_id!r} not found."
        raise NotFoundError(msg)

    def version() -> str:
        bounds = bind_all(db, project, drawn)
        return json.dumps([None if b is None else b.version for b in bounds])

    return View(folder, folder, entries, version)


def _open_figure(db: Session, access: Access, scope_id: str) -> View:
    """Open the board of the project file `scope_id`."""
    project = access.project
    path = normalized_path(scope_id)
    posix = PurePosixPath(path)
    if not posix.parts or posix.is_absolute() or ".." in posix.parts:
        msg = f"File {scope_id!r} not found."
        raise NotFoundError(msg)
    [state] = files.peek(db, project, [path])
    files.raise_unless_servable(project, state)

    def describe() -> FileDescription:
        return described(resolve_workdir_file(project, path), path)

    entries = file_outcomes(
        FileSubject(
            path,
            state.size,
            knowledge_for(project.model_id),
            functools.partial(files.file_names, project),
            describe,
        )
    )
    drawn = [e.definition for e in entries if e.definition is not None]

    def version() -> str:
        bounds = bind_all(db, project, drawn)
        versions = [None if b is None else b.version for b in bounds]
        # Peeked again: describing fetches a lazy link, which changes its mtime.
        [now] = files.peek(db, project, [path])
        return json.dumps([now.size, now.mtime_ns, versions])

    return View(path, posix.name, entries, version)


def _run_folders(db: Session, project: Project) -> set[str]:
    listing = scan(db, project, live=True)
    return {e.run_folder for e in listing.entries if e.run_folder is not None}


def _members_version(project: Project, member_ids: list[str]) -> str:
    """Return the members' record versions, `missing` for one that is no record."""
    seen = []
    for member in sorted(member_ids):
        record = optional_network(project, member)
        seen.append((member, "missing" if record is None else record_version(record)))
    return json.dumps(seen)


def _draw_checked(scope: Scope, access: Access, definition: ChartDefinition) -> None:
    """Draw `definition` once, so an undrawable figure is refused before placing."""
    response = render_chart_response(scope.db, access.project, definition)
    refuse_unmatched_patch(response)


def _check_results_item(
    scope: Scope, access: Access, label: str, item: PlaceDefinition
) -> None:
    if binding_of(item.definition) != "records":
        msg = (
            f"{label} is file-bound; a results board draws network charts. "
            "Place input figures with inputs= on the run folder's board."
        )
        raise UnprocessableError(msg)
    _opened(scope.db, access.project, getattr(item.definition, "networks", ()))
    _draw_checked(scope, access, item.definition)
    if scope.scope_id not in bind(scope.db, access.project, item.definition).paths:
        msg = f"{label} does not draw the network {scope.scope_id!r}."
        raise UnprocessableError(msg)


def _check_inputs_item(
    scope: Scope, access: Access, label: str, item: PlaceDefinition
) -> None:
    """Refuse an item an inputs board cannot take."""
    if binding_of(item.definition) != "files":
        msg = f"{label} is network-bound; an inputs board takes file-bound charts."
        raise UnprocessableError(msg)
    paths = bind(scope.db, access.project, item.definition).paths
    for state in files.peek(scope.db, access.project, list(paths)):
        if state.state == "missing":
            msg = f"{label}: the project has no file {state.path!r}."
            raise NotFoundError(msg)


def _check_compare_item(
    scope: Scope, access: Access, label: str, item: PlaceDefinition
) -> None:
    """Refuse an item a compare board cannot take."""
    definition = item.definition
    if not isinstance(definition, CompareChart):
        msg = f"{label}: a Compare board takes compare-source definitions."
        raise UnprocessableError(msg)
    records = _opened(scope.db, access.project, definition.networks)
    for network, record in zip(definition.networks, records, strict=True):
        if not record_profile(record).solved:
            msg = f"{label}: the network {network!r} is not solved."
            raise UnprocessableError(msg)
    _draw_checked(scope, access, definition)


def _check_figure_item(
    scope: Scope, access: Access, label: str, item: PlaceDefinition
) -> None:
    """Refuse an item the board of a file cannot take."""
    if binding_of(item.definition) != "files":
        msg = f"{label} is network-bound; a file's board takes file-bound charts."
        raise UnprocessableError(msg)
    # The first path is the drawn file, a window or join file follows it.
    paths = bind(scope.db, access.project, item.definition).paths
    if paths[0] != scope.scope_id:
        msg = (
            f"{label} must draw the file {scope.scope_id!r}; "
            "another file may only be its window or join."
        )
        raise UnprocessableError(msg)
    for state in files.peek(scope.db, access.project, list(paths)):
        files.raise_unless_servable(access.project, state)
    response = render_file_response(scope.db, access.project, item.definition)
    refuse_unmatched_patch(response)


KINDS: dict[ScopeKind, BoardKind] = {
    "results": BoardKind("results", _open_results, _check_results_item),
    "inputs": BoardKind("inputs", _open_inputs, _check_inputs_item),
    "compare": BoardKind("compare", open_compare, _check_compare_item),
    "figure": BoardKind("figure", _open_figure, _check_figure_item),
}
