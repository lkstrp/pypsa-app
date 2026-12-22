"""The recipe registry: every default figure, by subject kind."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.schemas.catalogue import CatalogueEntry
from pypsa_app.backend.services.charts.recipes.compare import whole_skip
from pypsa_app.backend.services.charts.recipes.run_folder import (
    FilledFile,
    filled_files,
    holds_inputs,
    run_folder_outcomes,
    run_folder_recipes,
)
from pypsa_app.backend.services.charts.recipes.table import TABLE
from pypsa_app.backend.services.charts.recipes.types import (
    ComparedMember,
    NetworkSet,
    NetworkSubject,
    Recipe,
    RunFolderSubject,
    RunSubject,
    Subject,
    SubjectKind,
)

if TYPE_CHECKING:
    from knowledge import Knowledge

__all__ = [
    "ComparedMember",
    "FilledFile",
    "NetworkSet",
    "NetworkSubject",
    "Recipe",
    "RunFolderSubject",
    "RunSubject",
    "Subject",
    "SubjectKind",
    "filled_files",
    "holds_inputs",
    "outcomes",
    "recipe",
    "recipes",
]

_KIND_OF: dict[type, SubjectKind] = {
    NetworkSubject: "network",
    RunSubject: "run",
    RunFolderSubject: "run-folder",
    NetworkSet: "networks",
}


def recipes(kind: SubjectKind, knowledge: Knowledge | None = None) -> list[Recipe]:
    """Return the recipes drawn over a `kind` of subject, in display order.

    The run-folder recipes come from the input-figure cards of `knowledge`.
    """
    if kind == "run-folder":
        return run_folder_recipes(knowledge) if knowledge is not None else []
    return [r for r in TABLE if r.subject == kind]


def recipe(slug: str) -> Recipe:
    """Return the recipe named `slug`; KeyError when there is none."""
    for r in TABLE:
        if r.slug == slug:
            return r
    raise KeyError(slug)


def outcomes(subject: Subject) -> list[CatalogueEntry]:
    """Every recipe over `subject`, drawn or skipped, in display order."""
    if isinstance(subject, RunFolderSubject):
        return run_folder_outcomes(subject)
    whole = whole_skip(subject.members) if isinstance(subject, RunSubject) else None
    entries = []
    for r in recipes(_KIND_OF[type(subject)]):
        built = whole or r.build(subject)
        if isinstance(built, str):
            entries.append(
                CatalogueEntry(
                    slug=r.slug,
                    title=r.title,
                    role=r.role,
                    first_look=r.first_look,
                    skipped=built,
                )
            )
        else:
            entries.append(
                CatalogueEntry(
                    slug=r.slug,
                    title=r.title,
                    role=r.role,
                    first_look=r.first_look,
                    definition=built,
                )
            )
    return entries
