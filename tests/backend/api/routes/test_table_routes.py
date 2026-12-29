"""`POST /tables/render`, the stateless table surface."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

import numpy as np
import pytest
import xarray as xr
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.tables import router as tables_router
from pypsa_app.backend.schemas.tables import MAX_TABLE_COLUMNS
from pypsa_app.backend.services.charts import limits
from pypsa_app.backend.workdir.paths import project_dir
from tests.support.record_copies import (
    add_record_copy,
    solved_dispatch_network,
    template,
)
from tests.support.users import add_project, add_user, authenticate_as

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import APIRouter, FastAPI
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project

# One worker writes the record.
pytestmark = pytest.mark.xdist_group("chart_routes")

_QUERY = {"metric": "optimal_capacity", "groupby": ["carrier"]}
_CSV = "bus,year,p\nb1,2030,1.5\nb2,2030,\nb1,2040,inf\n"


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((tables_router, ""),)


def _row(project: Project) -> str:
    rel = f"networks/{uuid.uuid4().hex[:8]}.record"
    return add_record_copy(project, rel, solved_dispatch_network)


@pytest.fixture
def owned(app: FastAPI, db: Session) -> Project:
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)
    return project


def _input(project: Project, name: str) -> Path:
    target = project_dir(project) / "inputs" / name
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


def _render(app: FastAPI, project: Project, definition: dict) -> object:
    return TestClient(app).post(
        "/tables/render",
        json={"project_id": str(project.id), "definition": definition},
    )


def _statistics(networks: list[str], **query: object) -> dict:
    return {
        "source": "statistics",
        "networks": networks,
        "query": {**_QUERY, **query},
    }


def _file(path: str, **query: object) -> dict:
    return {"source": "table", "files": [path], "query": query}


def test_statistics_over_one_network(app: FastAPI, owned: Project) -> None:
    res = _render(app, owned, _statistics([_row(owned)]))

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["columns"] == [
        {"name": "carrier", "numeric": False},
        {"name": "optimal_capacity", "numeric": True},
    ]
    assert body["unit"] == "MW"
    assert body["title"] == "Optimal capacity"
    assert body["total_rows"] == len(body["rows"]) > 0
    assert len(body["networks"]) == 1
    network, _ = template(solved_dispatch_network)
    wind = network.generators.query("carrier == 'wind'").p_nom_opt.sum()
    assert dict(body["rows"])["wind"] == pytest.approx(wind)


def test_statistics_over_two_networks_lead_with_the_network(
    app: FastAPI, owned: Project
) -> None:
    paths = [_row(owned), _row(owned)]

    res = _render(app, owned, _statistics(paths))

    assert res.status_code == 200, res.text
    body = res.json()
    names = [c["name"] for c in body["columns"]]
    assert names == ["network", "carrier", "optimal_capacity"]
    assert {row[0] for row in body["rows"]} == set(paths)
    assert [n["id"] for n in body["networks"]] == paths
    assert body["unit"] == "MW"


def test_statistics_with_three_dimensions(app: FastAPI, owned: Project) -> None:
    definition = _statistics([_row(owned)], groupby=["carrier", "bus_carrier", "bus"])

    res = _render(app, owned, definition)

    assert res.status_code == 200, res.text
    names = [c["name"] for c in res.json()["columns"]]
    assert names == ["carrier", "bus_carrier", "bus", "optimal_capacity"]


def test_an_empty_statistic_is_refused(app: FastAPI, owned: Project) -> None:
    filters = {"components": ["Generator"], "carrier": ["nope"]}

    res = _render(app, owned, _statistics([_row(owned)], filters=filters))

    assert res.status_code == 422
    assert "the statistic is empty for this query" in res.json()["detail"]


def test_csv_columns_and_filters(app: FastAPI, owned: Project) -> None:
    _input(owned, "a.csv").write_text(_CSV)

    res = _render(
        app,
        owned,
        _file("inputs/a.csv", columns=["p", "bus"], filters={"year": 2030}),
    )

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["columns"] == [
        {"name": "p", "numeric": True},
        {"name": "bus", "numeric": False},
    ]
    assert body["rows"] == [[1.5, "b1"], [None, "b2"]]
    assert body["networks"] == []
    assert body["unit"] is None
    assert body["title"] == "a.csv"


def test_infinity_is_null(app: FastAPI, owned: Project) -> None:
    _input(owned, "a.csv").write_text(_CSV)

    res = _render(app, owned, _file("inputs/a.csv", filters={"year": 2040}))

    assert res.json()["rows"] == [["b1", 2040.0, None]]


def _write_nc(path: Path) -> None:
    xr.Dataset(
        {"cf": (("time", "bus"), [[1.0, 2.0], [3.0, 4.0]])},
        coords={
            "time": [f"2030-01-0{d}" for d in (1, 2)],
            "bus": ["b1", "b2"],
        },
    ).assign_coords(time=lambda d: d.time.astype("datetime64[ns]")).to_netcdf(path)


def test_netcdf_rows_honor_columns_filters_and_reduce(
    app: FastAPI, owned: Project
) -> None:
    _write_nc(_input(owned, "a.nc"))

    res = _render(app, owned, _file("inputs/a.nc", filters={"bus": "b2"}))
    reduced = _render(
        app,
        owned,
        _file("inputs/a.nc", reduce={"time": "mean"}, columns=["cf", "bus"]),
    )

    assert res.status_code == 200, res.text
    assert [c["name"] for c in res.json()["columns"]] == ["time", "bus", "cf"]
    assert res.json()["rows"] == [
        ["2030-01-01T00:00:00", "b2", 2.0],
        ["2030-01-02T00:00:00", "b2", 4.0],
    ]
    assert reduced.status_code == 200, reduced.text
    assert reduced.json()["rows"] == [[2.0, "b1"], [3.0, "b2"]]


def test_netcdf_filters_apply_before_a_reduction_reads(
    app: FastAPI, owned: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_nc(_input(owned, "a.nc"))
    read: list[int] = []
    real = xr.DataArray.mean

    def spy(da: xr.DataArray, *args: Any, **kwargs: Any) -> xr.DataArray:
        read.append(da.size)
        return real(da, *args, **kwargs)

    monkeypatch.setattr(xr.DataArray, "mean", spy)

    res = _render(
        app,
        owned,
        _file("inputs/a.nc", reduce={"time": "mean"}, filters={"bus": "b2"}),
    )

    assert res.status_code == 200, res.text
    assert res.json()["rows"] == [["b2", 3.0]]
    assert read == [2]


def test_netcdf_reduced_over_every_dimension_is_one_row(
    app: FastAPI, owned: Project
) -> None:
    _write_nc(_input(owned, "a.nc"))

    res = _render(
        app, owned, _file("inputs/a.nc", reduce={"time": "mean", "bus": "sum"})
    )

    assert res.status_code == 200, res.text
    assert res.json()["columns"] == [{"name": "cf", "numeric": True}]
    assert res.json()["rows"] == [[5.0]]


def test_a_filtered_netcdf_dimension_without_a_coordinate_keeps_its_positions(
    app: FastAPI, owned: Project
) -> None:
    xr.Dataset({"cf": ("bus", [10.0, 11.0, 12.0])}).to_netcdf(_input(owned, "a.nc"))

    res = _render(app, owned, _file("inputs/a.nc", filters={"bus": [1, 2]}))

    assert res.status_code == 200, res.text
    assert res.json()["rows"] == [[1, 11.0], [2, 12.0]]


def test_a_netcdf_selection_over_the_row_limit_is_422(
    app: FastAPI, owned: Project
) -> None:
    xr.Dataset(
        {"cf": (("time", "bus"), np.zeros((limits.MAX_ROWS, 2)))},
        coords={"bus": ["b1", "b2"]},
    ).to_netcdf(_input(owned, "a.nc"))

    res = _render(app, owned, _file("inputs/a.nc"))
    narrowed = _render(app, owned, _file("inputs/a.nc", filters={"bus": "b1"}))

    assert res.status_code == 422, res.text
    assert "200000 rows" in res.json()["detail"]
    assert narrowed.status_code == 200, narrowed.text


def test_rows_are_cut_and_counted(app: FastAPI, owned: Project) -> None:
    _input(owned, "long.csv").write_text("i\n" + "\n".join(map(str, range(1001))))

    res = _render(app, owned, _file("inputs/long.csv"))

    body = res.json()
    assert len(body["rows"]) == 1000
    assert body["rows"][-1] == [999.0]
    assert body["total_rows"] == 1001


def test_a_csv_over_the_column_limit_is_422_until_columns_narrow_it(
    app: FastAPI, owned: Project
) -> None:
    width = MAX_TABLE_COLUMNS + 1
    names = [f"g{i}" for i in range(width)]
    _input(owned, "wide.csv").write_text(
        f"{','.join(names)}\n{','.join(['1'] * width)}\n"
    )

    res = _render(app, owned, _file("inputs/wide.csv"))
    narrowed = _render(app, owned, _file("inputs/wide.csv", columns=names[1:]))

    assert res.status_code == 422, res.text
    assert f"{width} columns" in res.json()["detail"]
    assert "`columns`" in res.json()["detail"]
    assert narrowed.status_code == 200, narrowed.text
    assert len(narrowed.json()["columns"]) == MAX_TABLE_COLUMNS


@pytest.mark.parametrize(
    ("query", "listed"),
    [
        ({"columns": ["nope"]}, "bus, year, p"),
        ({"filters": {"nope": 1}}, "bus, year, p"),
        ({"variable": "p"}, "CSV"),
        ({"reduce": {"bus": "sum"}}, "CSV"),
        ({"columns": ["p", "p"]}, "twice"),
    ],
    ids=["column", "filter", "variable", "reduce", "duplicate"],
)
def test_a_csv_query_that_cannot_apply_is_422(
    app: FastAPI, owned: Project, query: dict, listed: str
) -> None:
    _input(owned, "a.csv").write_text(_CSV)

    res = _render(app, owned, _file("inputs/a.csv", **query))

    assert res.status_code == 422, res.text
    assert listed in res.json()["detail"]


@pytest.mark.parametrize(
    ("query", "listed"),
    [
        ({"variable": "nope"}, "cf"),
        ({"filters": {"nope": 1}}, "time, bus, cf"),
        ({"reduce": {"nope": "sum"}}, "time, bus"),
    ],
    ids=["variable", "filter", "reduce"],
)
def test_an_unknown_netcdf_name_is_422_listing_the_valid_ones(
    app: FastAPI, owned: Project, query: dict, listed: str
) -> None:
    _write_nc(_input(owned, "a.nc"))

    res = _render(app, owned, _file("inputs/a.nc", **query))

    assert res.status_code == 422, res.text
    assert listed in res.json()["detail"]


def test_a_missing_file_is_404(app: FastAPI, owned: Project) -> None:
    res = _render(app, owned, _file("inputs/gone.csv"))

    assert res.status_code == 404, res.text
    assert res.json()["state"] == "missing"


def test_a_project_the_caller_cannot_see_is_404(app: FastAPI, db: Session) -> None:
    project = add_project(db, add_user(db))
    authenticate_as(app, add_user(db))

    res = _render(app, project, _file("inputs/a.csv"))

    assert res.status_code == 404, res.text


def test_float32_values_render_as_their_shortest_decimal(
    app: FastAPI, owned: Project
) -> None:
    values = np.array([0.1, 1429.8, np.nan], dtype="float32")
    xr.Dataset({"cf": ("bus", values)}, coords={"bus": ["a", "b", "c"]}).to_netcdf(
        _input(owned, "cf.nc")
    )

    res = _render(app, owned, _file("inputs/cf.nc"))

    assert res.status_code == 200, res.text
    assert res.json()["rows"] == [["a", 0.1], ["b", 1429.8], ["c", None]]


def test_a_carrier_filter_holds_at_most_500_values(
    app: FastAPI, owned: Project
) -> None:
    definition = _statistics([_row(owned)])
    carriers = ["wind", *(f"c{i}" for i in range(500))]

    definition["query"] = {**_QUERY, "filters": {"carrier": carriers}}
    assert _render(app, owned, definition).status_code == 422

    definition["query"] = {**_QUERY, "filters": {"carrier": carriers[:500]}}
    res = _render(app, owned, definition)
    assert res.status_code == 200, res.text
