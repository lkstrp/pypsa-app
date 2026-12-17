"""The catalogue of a run's Inputs board: the model's input rows over the run's files.

A row of the knowledge's inputs cards names a file with placeholders, the query
that draws it and the slots it fills on the board. Here each slot becomes a
catalogue entry for one run folder, drawn when its files are in the project and
skipped when they are not.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.schemas.catalogue import CatalogueEntry
from pypsa_app.backend.services.charts.definition import parse_definition

if TYPE_CHECKING:
    from collections.abc import Callable

    from knowledge import BoardSlot, InputFile, Knowledge

__all__ = ["input_paths", "inputs_catalogue"]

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

    def first(self, path: str) -> dict[str, str] | None:
        """Return the values of the placeholders left in `path`'s name.

        They come from the first file in name order that fits, or `None` when no file
        does.
        """
        posix = PurePosixPath(path)
        pattern = ""
        last = 0
        for match in _PLACEHOLDER.finditer(posix.name):
            pattern += re.escape(posix.name[last : match.start()])
            pattern += f"(?P<{match[1]}>[^/]+)"
            last = match.end()
        pattern += re.escape(posix.name[last:])
        for name in self.names(posix.parent.as_posix()):
            found = re.fullmatch(pattern, name)
            if found is not None:
                return found.groupdict()
        return None


def _entry(
    folders: _Folders, file: InputFile, slot: BoardSlot, run: str
) -> tuple[CatalogueEntry, bool]:
    """Return the slot's entry, and whether the row's own file is in the project."""
    values = {"run": run, **slot.values}
    path = _fill(file.path, values)
    if _PLACEHOLDER.search(path):
        found = folders.first(path)
        values |= found or {}
        path = _fill(path, values)
    title = _fill(slot.title, values)
    role = _fill(slot.shows or file.shows, values)
    present = not _PLACEHOLDER.search(path) and folders.has(path)
    paths = [_fill(p, values) for p in input_paths(file)]
    if any(_PLACEHOLDER.search(p) or not folders.has(p) for p in paths):
        skipped = CatalogueEntry(
            slug=slot.slug, title=title, role=role, skipped="NO_FILE"
        )
        return skipped, present
    query = _fill_all(file.query, values)
    join = query.get("join")
    raw: dict[str, Any] = {
        "source": file.source,
        "files": [path, *([join["file"]] if isinstance(join, dict) else [])],
        "query": query,
    }
    if file.form is not None:
        raw["form"] = file.form
    entry = CatalogueEntry(
        slug=slot.slug, title=title, role=role, definition=parse_definition(raw)
    )
    return entry, present


def inputs_catalogue(
    knowledge: Knowledge, run: str, list_files: Callable[[str], list[str]]
) -> tuple[list[CatalogueEntry], bool]:
    """Return one entry per board slot of the model's input rows.

    This is for the run folder `run`, plus whether the project holds any row's own file
    for it.

    `list_files` gives the file names of a project folder, none for a missing one.
    """
    folders = _Folders(list_files)
    found = [
        _entry(folders, file, slot, run)
        for file in knowledge.input_files()
        for slot in file.board
    ]
    return [entry for entry, _ in found], any(present for _, present in found)
