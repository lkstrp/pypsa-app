"""The board merge is pure: catalogue entries and rows in, figures out."""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import TYPE_CHECKING

from pypsa_app.backend.models.boards import EntryOrigin
from pypsa_app.backend.schemas.chart_style import ChartStyle
from pypsa_app.backend.services.boards.merge import fingerprint, merge, missing
from pypsa_app.backend.services.boards.stored import StoredRow
from pypsa_app.backend.services.charts import render
from pypsa_app.backend.services.charts.registry import title_of
from tests.support.catalogue import catalogue, make

if TYPE_CHECKING:
    from pypsa_app.backend.schemas.catalogue import CatalogueEntry
    from pypsa_app.backend.schemas.charts import ChartDefinition


def entries() -> list[CatalogueEntry]:
    """The catalogue without first-look entries: every slot starts shown."""
    return [e.model_copy(update={"first_look": False}) for e in catalogue(make(), "n")]


def drawable(items: list[CatalogueEntry]) -> list[CatalogueEntry]:
    return [e for e in items if e.definition is not None]


def variant(items: list[CatalogueEntry]) -> ChartDefinition:
    week = next(e for e in items if e.slug == "balance-week")
    return week.definition.model_copy(update={"fold": 3})


def row(
    *,
    slug: str | None = None,
    definition: ChartDefinition | None = None,
    position: int = 0,
    caption: str | None = None,
) -> StoredRow:
    return StoredRow(
        id=uuid.uuid4(),
        slug=slug,
        position=position,
        origin=EntryOrigin.ASKED,
        document=uuid.uuid4() if definition else None,
        version=1 if definition else None,
        name=title_of(definition) if definition else None,
        definition=definition,
        caption=caption,
    )


def test_catalogue_only_board_keeps_catalogue_order() -> None:
    items = entries()
    figures, hidden = merge(items, [])
    assert [f.entry_id for f in figures] == [e.slug for e in drawable(items)]
    assert {f.origin for f in figures} == {"catalogue"}
    assert figures[0].title == items[0].title
    assert figures[0].gist == items[0].role
    assert hidden == []


def test_appended_row_comes_after_the_catalogue() -> None:
    items = entries()
    other = variant(items)
    stored = row(definition=other, caption="mine")
    figures, _ = merge(items, [stored])
    assert len(figures) == len(drawable(items)) + 1
    last = figures[-1]
    assert last.entry_id == str(stored.id)
    assert last.slug is None
    assert last.title == title_of(other)
    assert last.gist == "mine"


def test_appended_rows_without_a_document_are_missing_in_board_order() -> None:
    items = entries()
    later, earlier = row(position=2), row(position=1)
    rows = [later, row(slug=drawable(items)[0].slug), earlier]

    assert missing(rows) == [str(earlier.id), str(later.id)]
    assert missing([row(definition=variant(items))]) == []


def test_slug_row_with_definition_replaces_its_slot() -> None:
    items = entries()
    base = drawable(items)
    target = base[2]
    other = target.definition.model_copy(update={"fold": 3})
    figures, hidden = merge(items, [row(slug=target.slug, definition=other)])
    assert [f.entry_id for f in figures] == [e.slug for e in base]
    slot = figures[2]
    assert slot.origin == "adjusted"
    assert slot.definition == other
    assert slot.gist == target.role
    assert slot.title == target.title
    assert hidden == []


def test_slug_row_without_document_flips_its_slot() -> None:
    items = entries()
    base = drawable(items)
    figures, hidden = merge(items, [row(slug=base[1].slug)])
    assert base[1].slug not in [f.entry_id for f in figures]
    assert [(h.slug, h.title) for h in hidden] == [(base[1].slug, base[1].title)]


def test_hidden_slug_survives_a_redefinition() -> None:
    items = entries()
    base = drawable(items)
    stored = row(slug=base[1].slug)
    redefined = [
        e.model_copy(update={"definition": e.definition.model_copy(update={"fold": 5})})
        if e.slug == base[1].slug
        else e
        for e in items
    ]
    figures, hidden = merge(redefined, [stored])
    assert base[1].slug not in [f.entry_id for f in figures]
    assert [h.slug for h in hidden] == [base[1].slug]


def test_row_for_a_gone_slug_is_dropped() -> None:
    items = entries()
    other = variant(items)
    figures, hidden = merge(items, [row(slug="gone", definition=other)])
    assert [f.entry_id for f in figures] == [e.slug for e in drawable(items)]
    assert hidden == []


def test_fingerprint_ignores_absent_style_but_tells_a_restyled_copy_apart() -> None:
    plain = drawable(entries())[0].definition
    assert (
        fingerprint(plain)
        == hashlib.sha256(
            json.dumps(
                render.cache_dump(plain), sort_keys=True, separators=(",", ":")
            ).encode()
        ).hexdigest()
    )
    styled = plain.model_copy(update={"style": ChartStyle(colors={"wind": "red"})})
    patched = plain.model_copy(update={"echarts": {"animation": False}})
    assert len({fingerprint(plain), fingerprint(styled), fingerprint(patched)}) == 3
    figures, _ = merge(entries(), [row(definition=styled)])
    assert len(figures) == len(drawable(entries())) + 1


def test_a_stored_figure_equal_to_another_still_shows() -> None:
    items = entries()
    base = drawable(items)
    other = variant(items)
    slot = row(slug=base[0].slug, definition=base[1].definition)
    twins = [row(definition=other), row(definition=other)]
    figures, hidden = merge(items, [slot, *twins])
    assert [f.entry_id for f in figures] == [
        *(e.slug for e in base),
        *(str(t.id) for t in twins),
    ]
    assert hidden == []


def test_first_look_entries_start_shown_and_the_rest_hidden() -> None:
    items = catalogue(make(), "n")
    picked = [e.slug for e in drawable(items) if e.first_look]
    rest = [e.slug for e in drawable(items) if not e.first_look]
    assert picked
    assert rest

    figures, hidden = merge(items, [])
    assert [f.entry_id for f in figures] == picked
    assert [h.slug for h in hidden] == rest

    order = [e.slug for e in items].index
    figures, hidden = merge(items, [row(slug=rest[0]), row(slug=picked[0])])
    assert [f.entry_id for f in figures] == sorted([rest[0], *picked[1:]], key=order)
    assert [h.slug for h in hidden] == sorted([picked[0], *rest[1:]], key=order)


def test_a_board_without_a_drawn_first_look_entry_shows_everything() -> None:
    items = [
        e.model_copy(update={"definition": None}) if e.first_look else e
        for e in catalogue(make(), "n")
    ]
    figures, hidden = merge(items, [])
    assert [f.entry_id for f in figures] == [e.slug for e in drawable(items)]
    assert hidden == []
