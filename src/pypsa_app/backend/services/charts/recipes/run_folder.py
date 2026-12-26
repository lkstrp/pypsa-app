"""Run-folder recipes: the model's input rows over one run's files."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, NamedTuple

from pypsa_app.backend.schemas.catalogue import CatalogueEntry
from pypsa_app.backend.services.charts.recipes.paths import (
    PLACEHOLDER,
    Folders,
    Resolved,
    build_definition,
    fill,
    fill_all,
)

if TYPE_CHECKING:
    from knowledge import BoardSlot, InputFile
    from pypsa_app.backend.services.charts.recipes.types import RunFolderSubject

__all__ = [
    "FilledFile",
    "FolderOutcomes",
    "filled_files",
    "run_folder_outcomes",
]


def _resolve(folders: Folders, file: InputFile, slot: BoardSlot, run: str) -> Resolved:
    """Fill `{run}`, then the slot's values, then the name from the folder listing."""
    values = {"run": run, **slot.values}
    path = fill(file.path, values)
    if PLACEHOLDER.search(path):
        values |= folders.first(path) or {}
        path = fill(path, values)
    present = not PLACEHOLDER.search(path) and folders.has(path)
    return Resolved(values, path, present)


class FolderOutcomes(NamedTuple):
    """Every slot over a run folder, drawn or skipped."""

    entries: list[CatalogueEntry]
    # Whether the project holds any row's own file for the folder.
    present: bool


def run_folder_outcomes(subject: RunFolderSubject) -> FolderOutcomes:
    """Resolve every slot over the folder, listing each directory once."""
    folders = Folders(subject.list_files)
    entries = []
    present = False
    for file in subject.knowledge.input_files():
        for slot in file.board:
            found = _resolve(folders, file, slot, subject.folder)
            present = present or found.present
            built = build_definition(folders, file, found)
            entries.append(
                CatalogueEntry(
                    slug=slot.slug,
                    title=fill(slot.title, found.values),
                    role=fill(slot.shows or file.shows, found.values),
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
    folders = Folders(subject.list_files)
    rows = subject.knowledge.input_files()
    out = []
    for file in rows:
        base = {"run": subject.folder}
        sharing = [o for o in rows if o is not file and o.path == file.path]
        matches = [
            m
            for m in folders.matches(fill(file.path, base))
            if _claims(file, m) or not any(_claims(o, m) for o in sharing)
        ]
        for match in matches or [{}]:
            values = base | match
            out.append(
                FilledFile(
                    path=fill(file.path, values),
                    source=file.source,
                    form=file.form,
                    shows=fill(file.shows, values),
                    question=fill(file.question, values),
                    query=fill_all(file.query, values),
                    present=bool(matches),
                )
            )
    return out
