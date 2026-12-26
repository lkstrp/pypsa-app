"""The board merge: catalogue entries and stored rows to the figures shown."""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING

from pypsa_app.backend.schemas.boards import BoardFigure, HiddenFigure
from pypsa_app.backend.services.charts import render
from pypsa_app.backend.services.charts.recipes import file_title
from pypsa_app.backend.services.charts.registry import title_of

if TYPE_CHECKING:
    from pypsa_app.backend.schemas.catalogue import CatalogueEntry
    from pypsa_app.backend.schemas.charts import ChartDefinition
    from pypsa_app.backend.services.boards.stored import StoredRow


def fingerprint(definition: ChartDefinition) -> str:
    """Sha256 hex of the render cache dump plus `style` and `echarts` when set."""
    data = render.cache_dump(definition)
    for name in ("style", "echarts"):
        value = getattr(definition, name, None)
        if value is not None:
            data[name] = definition.model_dump(mode="json")[name]
    dump = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(dump.encode()).hexdigest()


def hidden_by_default(entries: list[CatalogueEntry]) -> set[str]:
    """Return the slots a board starts without.

    With a drawable first-look entry, the other drawable ones; else none.
    """
    drawn = [e for e in entries if e.definition is not None]
    if not any(e.first_look for e in drawn):
        return set()
    return {e.slug for e in drawn if not e.first_look}


def catalogue_figure(entry: CatalogueEntry) -> BoardFigure:
    """Return the figure of a catalogue slot no row adjusts; `entry` draws."""
    assert entry.definition is not None  # noqa: S101 - a skipped entry has no figure
    return BoardFigure(
        entry_id=entry.slug,
        slug=entry.slug,
        definition=entry.definition,
        title=entry.title,
        gist=entry.role,
        origin="catalogue",
        document=None,
    )


def merge(
    entries: list[CatalogueEntry], rows: list[StoredRow]
) -> tuple[list[BoardFigure], list[HiddenFigure]]:
    """Lay stored rows over the catalogue: the figures shown and the hidden slots.

    A slot without a row takes its default (`hidden_by_default`); a row
    without a document flips it. A row whose slug the catalogue no longer
    draws is dropped but stays stored. Of equal defaults the first wins. A
    stored figure always shows, and an appended row without one is in `missing`.
    """
    by_slug = {row.slug: row for row in rows if row.slug is not None}
    quiet = hidden_by_default(entries)
    figures: list[BoardFigure] = []
    hidden: list[HiddenFigure] = []
    seen: set[str] = set()

    for entry in entries:
        if entry.definition is None:
            continue
        row = by_slug.get(entry.slug)
        if row is None or row.definition is None:
            if (row is None) == (entry.slug in quiet):
                hidden.append(HiddenFigure(slug=entry.slug, title=entry.title))
                continue
            key = fingerprint(entry.definition)
            if key in seen:
                continue
            seen.add(key)
            figures.append(catalogue_figure(entry))
        else:
            figures.append(
                BoardFigure(
                    entry_id=entry.slug,
                    slug=entry.slug,
                    definition=row.definition,
                    title=file_title(entry.slug, row.definition, entry.title),
                    gist=row.caption or entry.role,
                    origin="adjusted",
                    document=None,
                )
            )

    appended = sorted((r for r in rows if r.slug is None), key=lambda r: r.position)
    for row in appended:
        if row.definition is None:
            continue
        definition = row.definition
        figures.append(
            BoardFigure(
                entry_id=str(row.id),
                slug=None,
                definition=definition,
                title=row.name or title_of(definition),
                gist=row.caption,
                origin=row.origin.value,
                document=None,
            )
        )
    return figures, hidden


def missing(rows: list[StoredRow]) -> list[str]:
    """Return the appended entries whose chart document is gone, in board order."""
    appended = sorted((r for r in rows if r.slug is None), key=lambda r: r.position)
    return [str(r.id) for r in appended if r.definition is None]
