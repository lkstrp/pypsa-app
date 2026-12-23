"""Run-folder recipes: the model's input rows over one run's files."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, NamedTuple

from pypsa_app.backend.schemas.catalogue import CatalogueEntry

if TYPE_CHECKING:
    from collections.abc import Callable

    from knowledge import BoardSlot, InputFile
    from pypsa_app.backend.schemas.catalogue import SkipReason
    from pypsa_app.backend.schemas.charts import ChartDefinition
    from pypsa_app.backend.services.charts.recipes.types import RunFolderSubject

__all__ = [
    "FilledFile",
    "FolderOutcomes",
    "filled_files",
    "input_paths",
    "run_folder_outcomes",
]

_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")


def _fill(text: str, values: dict[str, str]) -> str:
    return _PLACEHOLDER.sub(lambda m: values.get(m[1], m[0]), text)


def _fill_all(node: Any, values: dict[str, str]) -> Any:
    if isinstance(node, str):
        return _fill(node, values)
    if isinstance(node, list):
        return [_fill_all(item, values) for item in node]
    if isinstance(node, dict):
        return {key: _fill_all(item, values) for key, item in node.items()}
    return node


def input_paths(file: InputFile) -> list[str]:
    """Every path a row reads, placeholders kept: its file, window and join."""
    paths = [file.path]
    window = file.query.get("window")
    if isinstance(window, dict) and isinstance(window.get("file"), str):
        paths.append(window["file"])
    join = file.query.get("join")
    if isinstance(join, dict) and isinstance(join.get("file"), str):
        paths.append(join["file"])
    return paths


class _Folders:
    """The file names of project folders, each folder listed once."""

    def __init__(self, list_files: Callable[[str], list[str]]) -> None:
        self._list_files = list_files
        self._names: dict[str, list[str]] = {}

    def names(self, folder: str) -> list[str]:
        if folder not in self._names:
            self._names[folder] = sorted(self._list_files(folder))
        return self._names[folder]

    def has(self, path: str) -> bool:
        posix = PurePosixPath(path)
        return posix.name in self.names(posix.parent.as_posix())

    def matches(self, path: str) -> list[dict[str, str]]:
        """Return the placeholder values of every file fitting `path`, in name order."""
        posix = PurePosixPath(path)
        pattern = ""
        last = 0
        for match in _PLACEHOLDER.finditer(posix.name):
            pattern += re.escape(posix.name[last : match.start()])
            pattern += f"(?P<{match[1]}>[^/]+)"
            last = match.end()
        pattern += re.escape(posix.name[last:])
        found = (
            re.fullmatch(pattern, name) for name in self.names(posix.parent.as_posix())
        )
        return [m.groupdict() for m in found if m is not None]

    def first(self, path: str) -> dict[str, str] | None:
        """Return the placeholders of the first file fitting `path`, else `None`."""
        found = self.matches(path)
        return found[0] if found else None


@dataclass(frozen=True)
class _Resolved:
    values: dict[str, str]
    path: str
    present: bool


def _resolve(
    folders: _Folders, file: InputFile, slot: BoardSlot, run: str
) -> _Resolved:
    """Fill `{run}`, then the slot's values, then the name from the folder listing."""
    values = {"run": run, **slot.values}
    path = _fill(file.path, values)
    if _PLACEHOLDER.search(path):
        values |= folders.first(path) or {}
        path = _fill(path, values)
    present = not _PLACEHOLDER.search(path) and folders.has(path)
    return _Resolved(values, path, present)


def _definition(
    folders: _Folders, file: InputFile, found: _Resolved
) -> ChartDefinition | SkipReason:
    # Deferred: the source registry reaches the chart profile, which imports us.
    from pypsa_app.backend.services.charts.definition import (  # noqa: PLC0415
        parse_definition,
    )

    paths = [_fill(p, found.values) for p in input_paths(file)]
    if any(_PLACEHOLDER.search(p) or not folders.has(p) for p in paths):
        return "NO_FILE"
    query = _fill_all(file.query, found.values)
    join = query.get("join")
    raw: dict[str, Any] = {
        "source": file.source,
        "files": [found.path, *([join["file"]] if isinstance(join, dict) else [])],
        "query": query,
    }
    if file.form is not None:
        raw["form"] = file.form
    return parse_definition(raw)


class FolderOutcomes(NamedTuple):
    """Every slot over a run folder, drawn or skipped."""

    entries: list[CatalogueEntry]
    # Whether the project holds any row's own file for the folder.
    present: bool


def run_folder_outcomes(subject: RunFolderSubject) -> FolderOutcomes:
    """Resolve every slot over the folder, listing each directory once."""
    folders = _Folders(subject.list_files)
    entries = []
    present = False
    for file in subject.knowledge.input_files():
        for slot in file.board:
            found = _resolve(folders, file, slot, subject.folder)
            present = present or found.present
            built = _definition(folders, file, found)
            entries.append(
                CatalogueEntry(
                    slug=slot.slug,
                    title=_fill(slot.title, found.values),
                    role=_fill(slot.shows or file.shows, found.values),
                    definition=None if isinstance(built, str) else built,
                    skipped=built if isinstance(built, str) else None,
                )
            )
    return FolderOutcomes(entries, present)


@dataclass(frozen=True)
class FilledFile:
    """One input file of a run folder, every placeholder filled."""

    path: str
    source: str
    form: str | None
    shows: str
    question: str
    query: dict[str, Any]
    present: bool


def _claims(file: InputFile, values: dict[str, str]) -> bool:
    """Whether one of the row's board slots names these placeholder values."""
    return any(
        slot.values and slot.values.items() <= values.items() for slot in file.board
    )


def filled_files(subject: RunFolderSubject) -> list[FilledFile]:
    """Return one entry per listed file fitting a row, or one absent entry if none.

    A file fitting several rows' shared pattern goes to the rows whose board slots
    name it, or to each of them when none does.
    """
    folders = _Folders(subject.list_files)
    rows = subject.knowledge.input_files()
    out = []
    for file in rows:
        base = {"run": subject.folder}
        sharing = [o for o in rows if o is not file and o.path == file.path]
        matches = [
            m
            for m in folders.matches(_fill(file.path, base))
            if _claims(file, m) or not any(_claims(o, m) for o in sharing)
        ]
        for match in matches or [{}]:
            values = base | match
            out.append(
                FilledFile(
                    path=_fill(file.path, values),
                    source=file.source,
                    form=file.form,
                    shows=_fill(file.shows, values),
                    question=_fill(file.question, values),
                    query=_fill_all(file.query, values),
                    present=bool(matches),
                )
            )
    return out
