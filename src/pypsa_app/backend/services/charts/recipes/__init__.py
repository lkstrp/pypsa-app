"""The recipe registry: every default figure, by subject kind."""

from __future__ import annotations

from pypsa_app.backend.schemas.catalogue import CatalogueEntry
from pypsa_app.backend.services.charts.recipes.compare import whole_skip
from pypsa_app.backend.services.charts.recipes.file import file_outcomes, file_title
from pypsa_app.backend.services.charts.recipes.run_folder import (
    FilledFile,
    filled_files,
    run_folder_outcomes,
)
from pypsa_app.backend.services.charts.recipes.table import TABLE
from pypsa_app.backend.services.charts.recipes.types import (
    ComparedMember,
    FileSubject,
    NetworkSet,
    NetworkSubject,
    Recipe,
    RunFolderSubject,
    RunSubject,
    Subject,
    SubjectKind,
)

__all__ = [
    "ComparedMember",
    "FileSubject",
    "FilledFile",
    "NetworkSet",
    "NetworkSubject",
    "Recipe",
    "RunFolderSubject",
    "RunSubject",
    "Subject",
    "SubjectKind",
    "file_outcomes",
    "file_title",
    "filled_files",
    "outcomes",
    "recipe",
    "recipes",
    "run_folder_outcomes",
]

_KIND_OF: dict[type, SubjectKind] = {
    NetworkSubject: "network",
    RunSubject: "run",
    NetworkSet: "networks",
}


def recipes(kind: SubjectKind) -> list[Recipe]:
    """Return the recipes drawn over a `kind` of subject, in display order."""
    return [r for r in TABLE if r.subject == kind]


def recipe(slug: str) -> Recipe:
    """Return the recipe named `slug`; KeyError when there is none."""
    for r in TABLE:
        if r.slug == slug:
            return r
    raise KeyError(slug)


def outcomes(subject: Subject) -> list[CatalogueEntry]:
    """Every recipe over `subject`, drawn or skipped, in display order."""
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
