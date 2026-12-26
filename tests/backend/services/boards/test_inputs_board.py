"""The Inputs board of a run folder: the model's input rows over the run's files."""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.models import BoardEntry
from pypsa_app.backend.schemas.address import Address
from pypsa_app.backend.schemas.boards import PlaceDefinition
from pypsa_app.backend.services import boards
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.networks.records import network_detail
from pypsa_app.backend.services.networks.scan import scan
from tests.support.knowledge import FIXTURE_TREE
from tests.support.networks import stamp_example_record
from tests.support.settings import settings_override
from tests.support.users import add_project, admin_user, editor_access
from tests.support.workdir import put_file

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.boards import Board
    from pypsa_app.backend.services.access.policy import Access

RUN = "alpha-base"
CARD = """\
id: grids
title: Grid inputs
files:
- path: resources/{run}/regions.geojson
  source: geometry
  shows: The regions of the run.
  question: Which regions?
  query: {}
  board:
  - slug: regions
    title: Model regions
- path: resources/{run}/factor_{technology}.nc
  source: grid
  shows: Capacity factor of {technology}.
  question: Where is the resource good?
  query:
    window:
      file: resources/{run}/regions.geojson
  board:
  - slug: factor-wind
    title: Wind capacity factor
    shows: Capacity factor of a wind turbine.
    values:
      technology: wind
  - slug: factor-sun
    title: Solar capacity factor
    values:
      technology: sun
- path: resources/{run}/costs_{horizon}.csv
  source: table
  form: bar
  shows: Investment cost in {horizon}.
  question: What does it cost?
  query:
    x: technology
    value: investment
  board:
  - slug: costs
    title: Investment cost, {horizon}
- path: resources/{run}/plants.csv
  source: geometry
  shows: Not on the board.
  question: Where are the plants?
  query: {}
"""


@pytest.fixture
def project(db: Session, tmp_path: Path) -> Project:
    root = tmp_path / "knowledge"
    shutil.copytree(FIXTURE_TREE, root)
    (root / "models" / "alpha" / "inputs" / "grids.yaml").write_text(CARD)
    settings_override(app={"knowledge_dir": str(root), "default_model": "alpha"})
    project = add_project(db, admin_user(db))
    project.model_id = "alpha"
    db.commit()
    return project


@pytest.fixture
def editor(project: Project) -> Access:
    return editor_access(project)


def _board(db: Session, editor: Access, run: str = RUN) -> Board:
    return boards.board(db, editor, "inputs", run)


def _files(board: Board) -> dict[str, list[str]]:
    return {f.entry_id: f.definition.model_dump()["files"] for f in board.figures}


def test_a_slot_is_drawn_when_its_files_are_in_the_project(
    db: Session, project: Project, editor: Access
) -> None:
    put_file(project, f"resources/{RUN}/regions.geojson")
    put_file(project, f"resources/{RUN}/factor_wind.nc")

    board = _board(db, editor)

    assert (board.scope_kind, board.scope_id, board.name) == ("inputs", RUN, RUN)
    assert _files(board) == {
        "regions": [f"resources/{RUN}/regions.geojson"],
        "factor-wind": [f"resources/{RUN}/factor_wind.nc"],
    }
    wind = next(f for f in board.figures if f.slug == "factor-wind")
    assert (wind.title, wind.origin) == ("Wind capacity factor", "catalogue")
    assert wind.gist == "Capacity factor of a wind turbine."
    assert wind.definition.model_dump()["query"]["window"] == {
        "file": f"resources/{RUN}/regions.geojson",
        "property": None,
        "values": None,
    }
    assert [(e.slug, e.skipped) for e in board.skipped] == [
        ("factor-sun", "NO_FILE"),
        ("costs", "NO_FILE"),
    ]
    assert board.skipped[0].role == "Capacity factor of sun."


def test_a_slot_whose_window_file_is_missing_is_skipped(
    db: Session, project: Project, editor: Access
) -> None:
    put_file(project, f"resources/{RUN}/factor_wind.nc")
    put_file(project, f"resources/{RUN}/costs_2030.csv")

    board = _board(db, editor)

    assert [f.slug for f in board.figures] == ["costs"]
    assert "factor-wind" in {e.slug for e in board.skipped}


def test_a_run_folder_with_only_undrawable_inputs_has_a_board_of_skips(
    db: Session, project: Project, editor: Access
) -> None:
    put_file(project, f"resources/{RUN}/factor_wind.nc")

    board = _board(db, editor)

    assert board.figures == []
    assert "factor-wind" in {e.slug for e in board.skipped}


def test_an_open_placeholder_takes_the_first_file_in_name_order(
    db: Session, project: Project, editor: Access
) -> None:
    for horizon in (2040, 2030, 2050):
        put_file(project, f"resources/{RUN}/costs_{horizon}.csv")

    [figure] = _board(db, editor).figures

    assert figure.title == "Investment cost, 2030"
    assert figure.gist == "Investment cost in 2030."
    assert figure.definition.model_dump()["files"] == [
        f"resources/{RUN}/costs_2030.csv"
    ]


def test_a_run_folder_the_project_does_not_hold_is_not_found(
    db: Session, project: Project, editor: Access
) -> None:
    put_file(project, f"resources/{RUN}/regions.geojson")

    for run in ("other", "", "../" + RUN, "/etc"):
        with pytest.raises(NotFoundError):
            _board(db, editor, run)


def test_a_run_with_a_solved_network_and_no_inputs_has_a_board_of_skips(
    db: Session, project: Project, editor: Access
) -> None:
    source = f"results/{RUN}/networks/solved_2030.nc"
    stamp_example_record(
        project,
        f"results/{RUN}/networks/solved_2030.record",
        name="solved_2030",
        source_path=source,
    )

    board = _board(db, editor)

    [listed] = scan(db, project, live=False).entries
    assert listed.run_folder == RUN
    assert network_detail(db, editor, listed.path).run_folder == RUN
    assert board.figures == []
    assert len(board.skipped) == 4


def test_the_version_follows_the_drawn_files(
    db: Session, project: Project, editor: Access
) -> None:
    put_file(project, f"resources/{RUN}/regions.geojson")
    before = _board(db, editor).version

    assert _board(db, editor).version == before
    put_file(project, f"resources/{RUN}/regions.geojson", b"other bytes")

    assert _board(db, editor).version != before


def test_a_slot_can_be_hidden_and_restored(
    db: Session, project: Project, editor: Access
) -> None:
    put_file(project, f"resources/{RUN}/regions.geojson")

    hidden = boards.remove_entry(db, editor, "inputs", RUN, "regions")
    restored = boards.restore_entry(db, editor, "inputs", RUN, "regions")

    assert hidden.figures == []
    assert [h.slug for h in hidden.hidden] == ["regions"]
    assert [f.slug for f in restored.figures] == ["regions"]


def test_an_inputs_board_takes_file_bound_charts_only(
    db: Session, project: Project, editor: Access
) -> None:
    put_file(project, f"resources/{RUN}/regions.geojson")
    put_file(project, "data/extra.csv")
    extra = parse_definition(
        {"source": "table", "files": ["data/extra.csv"], "query": {"x": "a"}}
    )

    [placed] = boards.place_charts(
        db, editor, "inputs", RUN, [PlaceDefinition(definition=extra)], None
    )

    assert not placed.existing
    assert [f.slug for f in _board(db, editor).figures] == ["regions", None]


def test_a_missing_file_is_a_404_naming_item_and_path_and_writes_nothing(
    db: Session, project: Project, editor: Access
) -> None:
    put_file(project, f"resources/{RUN}/regions.geojson")
    put_file(project, "data/a.csv")
    item = PlaceDefinition(
        definition=parse_definition(
            {"source": "grid", "query": {}, "files": ["data/a.csv"]}
        )
    )
    missing = PlaceDefinition(
        definition=parse_definition(
            {"source": "grid", "query": {}, "files": ["data/none.csv"]}
        )
    )

    with pytest.raises(NotFoundError, match=r"Item 1.*data/none\.csv"):
        boards.place_charts(db, editor, "inputs", RUN, [item, missing], None)

    assert db.scalars(select(BoardEntry)).all() == []


def test_a_network_bound_item_is_refused_and_writes_nothing(
    db: Session, project: Project, editor: Access
) -> None:
    put_file(project, f"resources/{RUN}/regions.geojson")
    put_file(project, "data/a.csv")
    item = PlaceDefinition(
        definition=parse_definition(
            {"source": "grid", "query": {}, "files": ["data/a.csv"]}
        )
    )
    network = PlaceDefinition(
        definition=parse_definition({"source": "sankey", "networks": ["a.record"]})
    )

    with pytest.raises(UnprocessableError, match=r"Item 1 is network-bound"):
        boards.place_charts(db, editor, "inputs", RUN, [item, network], None)

    assert db.scalars(select(BoardEntry)).all() == []


def test_a_folder_written_another_way_locates_the_same_figure(
    db: Session, project: Project, editor: Access
) -> None:
    put_file(project, f"resources/{RUN}/regions.geojson")

    place, figure = boards.locate(
        db, editor, Address.parse(f"inputs:./{RUN}/#inputs/regions")
    )

    assert (str(place), figure.entry_id) == (
        f"inputs:{RUN}#inputs/regions",
        "regions",
    )
