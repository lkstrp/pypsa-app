"""The address: parse, print and resolve to a board figure."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.schemas.address import Address
from pypsa_app.backend.schemas.boards import AddEntry
from pypsa_app.backend.schemas.documents import ChartBody
from pypsa_app.backend.services import boards
from pypsa_app.backend.services.documents import store
from tests.support.compare_runs import CompareWorld
from tests.support.users import add_project, admin_user, editor_access
from tests.support.workdir import put_file

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


@pytest.mark.parametrize(
    ("text", "parsed"),
    [
        (
            "network:results/a/n.nc#results/energy-flows",
            Address(
                surface="network:results/a/n.nc",
                section="results",
                item="energy-flows",
            ),
        ),
        (
            f"run:{uuid.UUID(int=1)}#compare",
            Address(surface=f"run:{uuid.UUID(int=1)}", section="compare"),
        ),
        ("inputs:x", Address(surface="inputs:x")),
        ("network:n/c#d.record", Address(surface="network:n/c#d.record")),
        ("network:r#one/n/a.nc", Address(surface="network:r#one/n/a.nc")),
        (
            "network:n/c#d.record#results/e1",
            Address(surface="network:n/c#d.record", section="results", item="e1"),
        ),
    ],
)
def test_parse_and_print_round_trip(text: str, parsed: Address) -> None:
    assert Address.parse(text) == parsed
    assert str(parsed) == text


@pytest.mark.parametrize(
    "text",
    [
        "",
        "x",
        "Network:a",
        "1net:a",
        ":a",
        "network:",
        "inputs:x#",
        "inputs:x#/y",
        "inputs:x#a/",
        "a" * 33 + ":x",
    ],
)
def test_malformed_text_is_refused(text: str) -> None:
    with pytest.raises(UnprocessableError):
        Address.parse(text)


def _resolve(world: CompareWorld, text: str):
    return boards.resolve_address(world.db, world.editor, Address.parse(text))


def test_a_recipe_slug_resolves_to_its_figure(db: Session) -> None:
    world = CompareWorld(db)
    slug = next(f.slug for f in world.board().figures if f.slug)
    figure = _resolve(world, f"run:{world.run_id}#compare/{slug}")
    assert (figure.slug, figure.origin) == (slug, "catalogue")


def test_a_hidden_slug_is_refused(db: Session) -> None:
    world = CompareWorld(db)
    slug = next(f.slug for f in world.board().figures if f.slug)
    boards.remove_entry(db, world.editor, "compare", world.run_id, slug)
    with pytest.raises(UnprocessableError, match="hidden"):
        _resolve(world, f"run:{world.run_id}#compare/{slug}")


def test_a_stored_appended_row_resolves_by_its_entry_id(db: Session) -> None:
    world = CompareWorld(db)
    chart = world.chart(world.members()[:2])
    board = boards.add_entry(
        db, world.editor, "compare", world.run_id, AddEntry(definition=chart, title="T")
    )
    added = board.figures[-1]
    figure = _resolve(world, f"run:{world.run_id}#compare/{added.entry_id}")
    assert (figure.entry_id, figure.origin, figure.title) == (
        added.entry_id,
        "added",
        "T",
    )


def test_a_skipped_recipe_is_refused_with_its_reason(db: Session) -> None:
    world = CompareWorld(db, count=1)
    skipped = world.board().skipped[0]
    with pytest.raises(UnprocessableError, match=str(skipped.skipped)):
        _resolve(world, f"run:{world.run_id}#compare/{skipped.slug}")


def test_an_unknown_item_is_not_found(db: Session) -> None:
    world = CompareWorld(db)
    with pytest.raises(NotFoundError):
        _resolve(world, f"run:{world.run_id}#compare/nope")


@pytest.mark.parametrize(
    "text",
    [
        "network:a.nc#compare/x",
        "inputs:x#results/y",
        "run:{run}#outputs/x",
        "other:x#results/y",
    ],
)
def test_an_other_pairing_is_refused_with_the_board_sections(
    db: Session, text: str
) -> None:
    world = CompareWorld(db, count=0)
    with pytest.raises(UnprocessableError, match="figures live in"):
        _resolve(world, text.replace("{run}", world.run_id))


def test_a_run_with_no_folder_is_not_found(db: Session) -> None:
    world = CompareWorld(db, count=0)
    with pytest.raises(NotFoundError, match="no run folder"):
        _resolve(world, f"run:{world.run_id}#inputs/regions")


def test_run_inputs_open_the_inputs_board_of_its_folder(db: Session) -> None:
    world = CompareWorld(db, count=0)
    world.project.model_id = "pypsa-eur"
    world.run.config_snapshot = "run:\n  name: test\n"
    db.commit()
    # the project holds nothing of folder `test`, so its inputs board is not found
    with pytest.raises(NotFoundError, match="'test'"):
        _resolve(world, f"run:{world.run_id}#inputs/regions")


@pytest.mark.parametrize(
    ("kind", "scope_id", "text"),
    [
        ("results", "results/a.nc", "network:results/a.nc#results/e1"),
        ("inputs", "runs/test", "inputs:runs/test#inputs/e1"),
        ("results", "./results//a.nc/", "network:results/a.nc#results/e1"),
        ("inputs", "./runs//test/", "inputs:runs/test#inputs/e1"),
        (
            "compare",
            "11111111-2222-3333-4444-555555555555",
            "run:11111111-2222-3333-4444-555555555555#compare/e1",
        ),
    ],
)
def test_address_of_names_a_placed_figure_on_each_board(
    kind: str, scope_id: str, text: str
) -> None:
    address = boards.address_of(kind, scope_id, "e1")  # type: ignore[arg-type]
    assert str(address) == text
    assert Address.parse(text) == address


def test_adjusting_a_file_figure_stores_a_chart_on_its_slot(db: Session) -> None:
    project = add_project(db, admin_user(db))
    put_file(project, "data/costs.csv", b"tech,capex,opex\nwind,5,1\n")
    editor = editor_access(project)
    address = Address.parse("file:data/costs.csv#figure/file-bars")
    place, figure = boards.locate(db, editor, address)
    query = figure.definition.query.model_copy(update={"value": "opex"})
    body = ChartBody(definition=figure.definition.model_copy(update={"query": query}))
    chart = store.add(db, project.id, "chart", "Costs", body, author_id=editor.user.id)

    boards.point_at(db, editor, place, chart.id)
    db.commit()

    adjusted = boards.resolve_address(db, editor, address)
    assert (adjusted.slug, adjusted.document.id) == ("file-bars", chart.id)
    assert boards.place_of(db, project, address) == address
