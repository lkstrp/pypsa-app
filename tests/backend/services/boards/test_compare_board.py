"""The compare scope of the boards service: read, place, remove, restore."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.schemas.boards import PlaceDefinition
from pypsa_app.backend.schemas.documents import ChartBody
from pypsa_app.backend.services import boards
from pypsa_app.backend.services.boards.compare import run_members
from pypsa_app.backend.services.charts.recipes import outcomes
from pypsa_app.backend.services.documents import service as documents
from pypsa_app.backend.services.runs import control
from pypsa_app.backend.workdir.paths import project_dir
from tests.support.compare_runs import CompareWorld
from tests.support.networks import break_record

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def test_the_catalogue_appears_in_order_with_skips_reasoned(db: Session) -> None:
    world = CompareWorld(db)
    board = world.board()
    expected = outcomes(run_members(db, world.project, world.run))
    drawn = [e.slug for e in expected if e.definition is not None]
    assert [f.slug for f in board.figures] == drawn
    assert [e.slug for e in board.skipped] == [
        e.slug for e in expected if e.skipped is not None
    ]
    assert all(e.skipped for e in board.skipped)
    assert (board.scope_kind, board.scope_id) == ("compare", world.run_id)


def test_pointing_a_catalogue_slot_adjusts_it(db: Session) -> None:
    world = CompareWorld(db)
    slot = next(f for f in world.board().figures if f.slug)
    assert slot.slug is not None
    chart = documents.create(
        db,
        world.editor,
        "chart",
        "Chat chart",
        ChartBody(definition=world.chart(world.members()[:2], fold=3)),
        listed=False,
    )
    place = boards.address_of("compare", world.run_id, slot.slug)

    boards.point_at(db, world.editor, place, chart.id)
    db.commit()

    adjusted = next(f for f in world.board().figures if f.entry_id == slot.slug)
    assert adjusted.origin == "adjusted"
    assert adjusted.document is not None
    assert adjusted.document.id == chart.id


def test_a_compare_board_takes_solved_compare_figures(db: Session) -> None:
    """Appended over a network outside the run, and gone with the run."""
    world = CompareWorld(db)
    before = world.board().figures
    outside = world.stamp("outside", run=False)

    [placed] = world.place(
        PlaceDefinition(definition=world.chart([world.members()[0], outside]))
    )

    assert placed.existing is False
    figures = world.board().figures
    assert len(figures) == len(before) + 1
    assert figures[-1].entry_id == placed.entry_id

    assert len(world.rows()) == 1
    control._remove_row(db, world.run.id)
    assert world.rows() == []


def test_a_compare_board_refuses_what_it_cannot_draw(db: Session) -> None:
    world = CompareWorld(db)
    member = world.members()[0]
    raw = world.stamp("raw", run=False, done=False)

    for definition, error, message in (
        (parse_statistics(member), UnprocessableError, "compare-source"),
        (world.chart([member, raw]), UnprocessableError, "raw"),
        (world.chart([member, "networks/none.record"]), NotFoundError, None),
    ):
        with pytest.raises(error, match=message):
            world.place(PlaceDefinition(definition=definition))
        assert world.rows() == []


def parse_statistics(network: str) -> object:
    from pypsa_app.backend.services.charts.definition import (
        parse_definition,
    )

    return parse_definition(
        {
            "source": "statistics",
            "query": {"metric": "capex"},
            "networks": [network],
        }
    )


def test_a_one_member_run_has_no_figures_and_eight_few_members_skips(
    db: Session,
) -> None:
    world = CompareWorld(db, count=1)
    board = world.board()
    assert board.figures == []
    assert [e.skipped for e in board.skipped] == ["FEW_MEMBERS"] * 8


def test_the_version_follows_the_members(db: Session) -> None:
    world = CompareWorld(db)
    first = world.board().version
    assert world.board().version == first

    world.stamp("m0", run=True)
    rewritten = world.board().version
    world.stamp("m9", run=True)

    assert len({first, rewritten, world.board().version}) == 3


def test_a_run_of_thirteen_records_is_skipped_without_opening_one(db: Session) -> None:
    world = CompareWorld(db, count=13)
    for i in range(13):
        break_record(project_dir(world.project) / f"networks/m{i}.record")

    board = world.board()

    assert board.figures == []
    assert {e.skipped for e in board.skipped} == {"TOO_MANY_MEMBERS"}


def test_a_run_of_twelve_records_still_draws(db: Session) -> None:
    board = CompareWorld(db, count=12).board()

    assert board.figures
    assert "TOO_MANY_MEMBERS" not in {e.skipped for e in board.skipped}
