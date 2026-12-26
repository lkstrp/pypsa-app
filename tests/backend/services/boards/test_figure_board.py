"""The board of one project file: its default figure and what is placed on it."""

from __future__ import annotations

import os
import pathlib
from typing import TYPE_CHECKING, Any

import numpy as np
import pytest
import xarray as xr

from pypsa_app.backend import cache as cache_module
from pypsa_app.backend.errors import (
    BlobGoneError,
    NotFoundError,
    UnprocessableError,
)
from pypsa_app.backend.schemas.address import Address
from pypsa_app.backend.schemas.boards import PlaceDefinition
from pypsa_app.backend.schemas.documents import ChartBody
from pypsa_app.backend.services import boards
from pypsa_app.backend.services.boards import kinds
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.charts.inputs.describe import described
from pypsa_app.backend.services.charts.render import render_chart_request
from pypsa_app.backend.services.documents import store
from pypsa_app.backend.services.projects import publish as hub
from pypsa_app.backend.services.projects.files import LiveRunError
from pypsa_app.backend.workdir import tree
from pypsa_app.backend.workdir.tree import project_dir
from tests.backend.services.charts.gallery_cases import INPUTS
from tests.support.door import publish_and_refill
from tests.support.hubstore import hub_bucket
from tests.support.memo_cache import installed_memo_cache
from tests.support.settings import settings_override
from tests.support.users import add_project, admin_user, editor_access
from tests.support.workdir import add_live_run, put_file

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.boards import Board
    from pypsa_app.backend.services.access.policy import Access

CSV = b"tech,capex,opex\nwind,5,1\nsun,3,2\n"


@pytest.fixture
def project(db: Session) -> Project:
    settings_override()
    project = add_project(db, admin_user(db))
    put_file(project, "data/costs.csv", CSV)
    return project


@pytest.fixture
def editor(project: Project) -> Access:
    return editor_access(project)


def _board(db: Session, editor: Access, path: str = "data/costs.csv") -> Board:
    return boards.board(db, editor, "figure", path)


def _bar(value: str, *files: str) -> PlaceDefinition:
    definition = {
        "source": "table",
        "form": "bar",
        "files": list(files),
        "query": {"x": "tech", "value": value},
    }
    return PlaceDefinition(definition=parse_definition(definition))


def test_the_board_of_a_file_draws_its_default_under_its_base_name(
    db: Session, project: Project, editor: Access
) -> None:
    board = _board(db, editor, "data/./costs.csv")

    assert (board.scope_kind, board.scope_id, board.name) == (
        "figure",
        "data/costs.csv",
        "costs.csv",
    )
    assert [f.slug for f in board.figures] == ["file-bars"]
    assert kinds.board_name(db, project, "figure", "data/costs.csv") == "costs.csv"


@pytest.mark.parametrize("column", ["capex", "opex"])
def test_the_bars_of_a_file_are_headed_by_the_column_they_plot(
    db: Session, editor: Access, column: str
) -> None:
    if column != "capex":
        address = Address.parse("file:data/costs.csv#figure/file-bars")
        place, _ = boards.locate(db, editor, address)
        body = ChartBody(definition=_bar(column, "data/costs.csv").definition)
        chart = store.add(
            db, editor.project.id, "chart", "Costs", body, author_id=editor.user.id
        )
        boards.point_at(db, editor, place, chart.id)

    [figure] = _board(db, editor).figures

    assert figure.title == column


def test_a_file_without_a_figure_has_a_board_with_one_skip(
    db: Session, project: Project, editor: Access
) -> None:
    put_file(project, "notes.txt", b"hello")

    board = _board(db, editor, "notes.txt")

    assert board.figures == []
    assert [e.skipped for e in board.skipped] == ["NO_READER"]


def test_a_network_file_has_a_board_with_one_skip(
    db: Session, project: Project, editor: Access
) -> None:
    path = project_dir(project) / "network.nc"
    xr.Dataset(coords={"buses_i": np.array(["north", "south"], dtype="<U5")}).to_netcdf(
        path
    )

    board = _board(db, editor, "network.nc")

    assert board.figures == []
    assert [e.skipped for e in board.skipped] == ["NOTHING_TO_DRAW"]


@pytest.mark.parametrize(
    "path", ["/etc/passwd", "../x.csv", "data/../data/costs.csv", ".", "nope.csv"]
)
def test_a_path_that_names_no_project_file_is_not_found(
    db: Session, editor: Access, path: str
) -> None:
    with pytest.raises(NotFoundError):
        _board(db, editor, path)


def test_a_file_not_on_the_hub_during_a_live_run_is_refused(
    db: Session, project: Project, editor: Access
) -> None:
    add_live_run(db, project)

    with pytest.raises(LiveRunError):
        _board(db, editor, "results/later.csv")


def test_a_replaced_file_changes_the_version(
    db: Session, project: Project, editor: Access
) -> None:
    for path in ("data/costs.csv", "notes.txt"):
        local = put_file(project, path, CSV)
        first = _board(db, editor, path).version
        assert _board(db, editor, path).version == first

        os.utime(local, ns=(1, 1))

        assert _board(db, editor, path).version != first


@pytest.fixture
def lazy_csv(store_env, monkeypatch: pytest.MonkeyPatch) -> Iterator[Project]:
    """A project whose `data/big.csv` is a dangling tier link."""
    db, _user, project = store_env
    for _ in hub_bucket(monkeypatch):
        settings_override(mode="server", store={"lazy_min_bytes": 10})
        put_file(project, "data/big.csv", CSV)
        publish_and_refill(db, project)
        assert not (project_dir(project) / "data/big.csv").exists()
        yield project


def test_opening_fetches_a_lazy_link_to_describe_it(
    db: Session, lazy_csv: Project
) -> None:
    board = boards.board(db, editor_access(lazy_csv), "figure", "data/big.csv")

    assert [f.slug for f in board.figures] == ["file-bars"]
    assert (project_dir(lazy_csv) / "data/big.csv").read_bytes() == CSV


def test_fetching_a_lazy_link_does_not_change_the_version(
    db: Session, lazy_csv: Project
) -> None:
    access = editor_access(lazy_csv)
    first = boards.board(db, access, "figure", "data/big.csv").version

    assert boards.board(db, access, "figure", "data/big.csv").version == first


def test_a_fetch_error_passes_through(db: Session, lazy_csv: Project) -> None:
    def gone(_digest: str, _size: int | None) -> Path:
        msg = "gone"
        raise BlobGoneError(msg)

    tree.register_tier_fetcher(gone)
    try:
        with pytest.raises(BlobGoneError):
            boards.board(db, editor_access(lazy_csv), "figure", "data/big.csv")
    finally:
        tree.register_tier_fetcher(hub.fetch_into_tier)


def test_a_default_and_a_placed_chart_are_hidden_and_restored(
    db: Session, editor: Access
) -> None:
    boards.remove_entry(db, editor, "figure", "data/costs.csv", "file-bars")
    assert [h.slug for h in _board(db, editor).hidden] == ["file-bars"]

    board = boards.restore_entry(db, editor, "figure", "data/costs.csv", "file-bars")

    assert [f.slug for f in board.figures] == ["file-bars"]


def test_a_placed_chart_is_listed_as_a_row(db: Session, editor: Access) -> None:
    [placed] = boards.place_charts(
        db,
        editor,
        "figure",
        "data/costs.csv",
        [_bar("opex", "data/costs.csv")],
        None,
    )

    figures = _board(db, editor).figures

    assert [f.slug for f in figures] == ["file-bars", None]
    assert figures[1].entry_id == placed.entry_id


@pytest.mark.parametrize(
    "item",
    [
        _bar("opex", "data/other.csv"),
        PlaceDefinition(
            definition=parse_definition(
                {
                    "source": "grid",
                    "files": ["data/other.csv"],
                    "query": {"variable": "v", "window": {"file": "data/costs.csv"}},
                }
            )
        ),
    ],
    ids=["another-file", "only-as-the-window"],
)
def test_a_chart_that_does_not_draw_the_file_is_refused(
    db: Session, project: Project, editor: Access, item: PlaceDefinition
) -> None:
    put_file(project, "data/other.csv", CSV)

    with pytest.raises(
        UnprocessableError, match=r"must draw the file 'data/costs\.csv'"
    ):
        boards.place_charts(db, editor, "figure", "data/costs.csv", [item], None)


def test_a_chart_of_the_file_cut_to_a_window_is_placed(
    db: Session, project: Project, editor: Access
) -> None:
    for name in ("cells.nc", "regions.geojson"):
        put_file(project, name, (INPUTS / name).read_bytes())
    definition = parse_definition(
        {
            "source": "grid",
            "files": ["cells.nc"],
            "query": {
                "variable": "wind",
                "reduce": {"time": "mean"},
                "window": {"file": "regions.geojson"},
            },
        }
    )
    item = PlaceDefinition(definition=definition)

    [placed] = boards.place_charts(db, editor, "figure", "cells.nc", [item], None)

    figures = _board(db, editor, "cells.nc").figures
    assert placed.entry_id in [f.entry_id for f in figures]


def test_a_window_file_a_live_run_has_not_written_is_refused(
    db: Session, project: Project, editor: Access
) -> None:
    put_file(project, "cells.nc", (INPUTS / "cells.nc").read_bytes())
    add_live_run(db, project)
    definition = parse_definition(
        {
            "source": "grid",
            "files": ["cells.nc"],
            "query": {"variable": "wind", "window": {"file": "later.geojson"}},
        }
    )
    item = PlaceDefinition(definition=definition)

    with pytest.raises(LiveRunError, match=r"later\.geojson"):
        boards.place_charts(db, editor, "figure", "cells.nc", [item], None)


def test_a_network_chart_is_refused(db: Session, editor: Access) -> None:
    definition = parse_definition(
        {
            "source": "statistics",
            "form": "stacked_bar",
            "query": {"metric": "capex"},
            "networks": ["data/costs.csv"],
        }
    )
    item = PlaceDefinition(definition=definition)

    with pytest.raises(UnprocessableError, match="network-bound"):
        boards.place_charts(db, editor, "figure", "data/costs.csv", [item], None)


def test_an_undrawable_chart_is_refused_before_it_is_stored(
    db: Session, editor: Access
) -> None:
    with pytest.raises(UnprocessableError, match="nope"):
        boards.place_charts(
            db,
            editor,
            "figure",
            "data/costs.csv",
            [_bar("nope", "data/costs.csv")],
            None,
        )

    assert len(_board(db, editor).figures) == 1


async def test_a_grid_only_the_source_refuses_still_opens(
    db: Session, project: Project, editor: Access
) -> None:
    grid = xr.DataArray(
        np.ones((2, 3)), coords={"y": [0.0, 1.0], "x": [0.0, 1.0, 5.0]}, name="v"
    )
    grid.to_netcdf(project_dir(project) / "uneven.nc")

    [figure] = _board(db, editor, "uneven.nc").figures

    with pytest.raises(UnprocessableError):
        await render_chart_request(db, project, figure.definition)


def test_a_path_holding_a_hash_resolves(
    db: Session, project: Project, editor: Access
) -> None:
    put_file(project, "data/a#b.csv", CSV)
    address = Address.parse("file:data/a#b.csv#figure/file-bars")

    figure = boards.resolve_address(db, editor, address)

    assert figure.slug == "file-bars"
    assert boards.address_of("figure", "data/a#b.csv", "file-bars") == address


def test_a_description_is_memoized_by_content_and_suffix(project: Project) -> None:
    first = put_file(project, "a.csv", CSV)
    with installed_memo_cache() as memo:
        description = described(first, "a.csv")
        assert described(put_file(project, "b.csv", CSV), "b.csv") == description
        assert len([k for k in memo.store if k.startswith("filedesc:")]) == 1


def test_a_file_is_not_hashed_without_a_cache(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    local = put_file(project, "a.csv", CSV)
    opened: list[Path] = []
    real = pathlib.Path.open

    def counted(self: Path, *args: Any, **kwargs: Any) -> Any:
        opened.append(self)
        return real(self, *args, **kwargs)

    # pandas opens by name, so only hashing goes through `Path.open`.
    monkeypatch.setattr(pathlib.Path, "open", counted)
    cache_module.service.install(cache_module.DummyCacheService())
    try:
        assert described(local, "a.csv").kind == "csv"
    finally:
        cache_module.service.reset()

    assert local not in opened


def test_a_failed_description_is_not_stored(project: Project) -> None:
    broken = put_file(project, "a.nc", b"not netcdf")
    with installed_memo_cache() as memo:
        with pytest.raises(UnprocessableError):
            described(broken, "a.nc")

        assert not [k for k in memo.store if k.startswith("filedesc:")]
