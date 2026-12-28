"""The table source: a CSV or NetCDF file as a cartesian table."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd
import pytest
import xarray as xr

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import TableData
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.charts.registry import render_definition
from tests.backend.services.charts.helpers import bound_over
from tests.backend.services.charts.inputs import render_file_chart

if TYPE_CHECKING:
    from pathlib import Path

    from pypsa_app.backend.schemas.charts import ChartPayload


def _table(
    query: dict[str, Any],
    path: Path,
    form: str | None = None,
    facet: str | None = None,
) -> ChartPayload:
    return render_file_chart("table", query, {path.name: path}, form, facet=facet)


def _data(payload: ChartPayload) -> TableData:
    assert isinstance(payload.data, TableData)
    return payload.data


def _costs(tmp_path: Path) -> Path:
    path = tmp_path / "costs.csv"
    pd.DataFrame(
        {
            "technology": ["solar", "wind", "gas", "solar", "wind", "gas"],
            "measure": ["capex", "capex", "capex", "opex", "opex", "opex"],
            "year": [2030.0, "2030", "2030", "2030", "2030", "2030"],
            "cost": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0],
        }
    ).to_csv(path, index=False)
    return path


def test_scale_multiplies_the_aggregated_values(tmp_path: Path) -> None:
    payload = _table(
        {
            "x": "technology",
            "value": "cost",
            "filters": {"measure": "capex"},
            "scale": 0.5,
            "unit": "EUR/kW",
        },
        _costs(tmp_path),
    )

    assert sorted(_data(payload).rows) == [["gas", 1.5], ["solar", 0.5], ["wind", 1.0]]
    assert payload.unit == "EUR/kW"


def test_filtered_and_faceted_costs(tmp_path: Path) -> None:
    payload = _table(
        {
            "x": "year",
            "series": "technology",
            "filters": {"technology": ["solar", "wind"]},
            "unit": "EUR",
        },
        _costs(tmp_path),
        facet="measure",
    )
    data = _data(payload)
    enc = data.encoding
    assert (enc.x, enc.series, enc.facet, enc.time) == (
        "year",
        "technology",
        "measure",
        False,
    )
    assert data.columns == ["year", "technology", "measure", "value"]
    assert sorted(data.rows) == sorted(
        [
            [2030.0, "solar", "capex", 1.0],
            [2030.0, "wind", "capex", 2.0],
            [2030.0, "solar", "opex", 4.0],
            [2030.0, "wind", "opex", 5.0],
        ]
    )
    assert payload.unit == "EUR"
    assert payload.title == "cost"


def test_aggregate_sums_duplicates(tmp_path: Path) -> None:
    path = tmp_path / "d.csv"
    pd.DataFrame({"k": ["a", "a", "b"], "v": [1.0, 2.0, 5.0]}).to_csv(path, index=False)
    data = _data(_table({"value": "v", "x": "k"}, path))
    assert data.rows == [["a", 3.0], ["b", 5.0]]
    data = _data(_table({"x": "k", "aggregate": "mean"}, path))
    assert data.rows == [["a", 1.5], ["b", 5.0]]


def test_a_blank_cell_has_no_value_and_a_measured_zero_stays(tmp_path: Path) -> None:
    path = tmp_path / "blank.csv"
    path.write_text("country,capacity\nDE,100\nFR,\nPL,nan\nAT,0\nDE,\n")
    data = _data(_table({"x": "country", "value": "capacity"}, path))
    assert data.rows == [["DE", 100.0], ["FR", None], ["PL", None], ["AT", 0]]


def test_netcdf_reduced_to_time_by_name(tmp_path: Path) -> None:
    path = tmp_path / "t.nc"
    time = pd.date_range("2030-01-01", periods=3, freq="h")
    xr.Dataset(
        {"load": (("time", "name", "scenario"), np.arange(12.0).reshape(3, 2, 2))},
        coords={"time": time, "name": ["a", "b"], "scenario": ["s1", "s2"]},
    ).to_netcdf(path)
    payload = _table({"variable": "load", "x": "time", "series": "name"}, path)
    data = _data(payload)
    assert data.encoding.time is True
    assert data.encoding.series == "name"
    assert len(data.rows) == 6
    assert data.rows[0] == ["2030-01-01T00:00:00", "a", 0.0]
    assert any("scenario" in n and "first" in n for n in payload.notes)


def test_unknown_column_is_unprocessable(tmp_path: Path) -> None:
    with pytest.raises(UnprocessableError, match="nope"):
        _table({"x": "nope"}, _costs(tmp_path))


def test_heatmap_without_series_is_unprocessable(tmp_path: Path) -> None:
    with pytest.raises(UnprocessableError, match="series"):
        _table({"x": "technology"}, _costs(tmp_path), "heatmap")


def test_non_numeric_value_is_unprocessable(tmp_path: Path) -> None:
    with pytest.raises(UnprocessableError, match="measure"):
        _table(
            {"x": "technology", "value": "measure"},
            _costs(tmp_path),
        )


def test_value_defaults_to_the_only_numeric_column(tmp_path: Path) -> None:
    path = tmp_path / "n.csv"
    pd.DataFrame({"k": ["a", "b"], "amount": [1.0, 2.0], "label": ["x", "y"]}).to_csv(
        path, index=False
    )
    data = _data(_table({"x": "k"}, path))
    assert data.rows == [["a", 1.0], ["b", 2.0]]


def test_ambiguous_value_lists_columns(tmp_path: Path) -> None:
    path = tmp_path / "n.csv"
    pd.DataFrame({"k": ["a"], "p": [1.0], "q": [2.0]}).to_csv(path, index=False)
    with pytest.raises(UnprocessableError, match="p, q"):
        _table({"x": "k"}, path)


def test_too_many_series_is_unprocessable(tmp_path: Path) -> None:
    path = tmp_path / "s.csv"
    pd.DataFrame({"k": ["a"] * 30, "s": [str(i) for i in range(30)], "v": 1.0}).to_csv(
        path, index=False
    )
    with pytest.raises(UnprocessableError, match="series"):
        _table({"x": "k", "series": "s"}, path)


def _regions(tmp_path: Path, regions: list[str]) -> Path:
    path = tmp_path / "regions.csv"
    pd.DataFrame({"region": regions, "k": "a", "v": 1}).to_csv(path, index=False)
    return path


def test_nine_panels_are_drawn(tmp_path: Path) -> None:
    path = _regions(tmp_path, [f"r{i}" for i in range(9)])
    assert len(_data(_table({"x": "k"}, path, facet="region")).rows) == 9


@pytest.mark.parametrize("last", ["r9", ""], ids=["value", "empty_cell"])
def test_a_tenth_panel_is_refused(tmp_path: Path, last: str) -> None:
    path = _regions(tmp_path, [*(f"r{i}" for i in range(9)), last])
    with pytest.raises(UnprocessableError) as error:
        _table({"x": "k"}, path, facet="region")
    assert str(error.value) == (
        "10 panels on 'region' exceed the 9 a chart draws; "
        "filter region to fewer values"
    )


def test_csv_with_variable_is_unprocessable(tmp_path: Path) -> None:
    with pytest.raises(UnprocessableError, match="variable"):
        _table({"variable": "cost", "x": "technology"}, _costs(tmp_path))


def _cube(tmp_path: Path, names: tuple[str, ...]) -> Path:
    path = tmp_path / "c.nc"
    coords = {"time": [0, 1], "name": ["a", "b"]}
    xr.Dataset(
        {n: (("time", "name"), np.ones((2, 2))) for n in names}, coords=coords
    ).to_netcdf(path)
    return path


def test_netcdf_single_variable_is_picked(tmp_path: Path) -> None:
    data = _data(_table({"x": "time", "series": "name"}, _cube(tmp_path, ("load",))))
    assert len(data.rows) == 4


def test_netcdf_ambiguous_variable_is_unprocessable(tmp_path: Path) -> None:
    with pytest.raises(UnprocessableError, match="a, b"):
        _table({"x": "time"}, _cube(tmp_path, ("a", "b")))


def test_reducing_a_drawn_dimension_is_unprocessable(tmp_path: Path) -> None:
    with pytest.raises(UnprocessableError, match="reduce"):
        _table(
            {"x": "time", "series": "name", "reduce": {"time": "mean"}},
            _cube(tmp_path, ("load",)),
        )


def _series_nc(path: Path) -> Path:
    xr.Dataset({"v": (("time",), [1.0, 2.0])}, coords={"time": [0, 1]}).to_netcdf(path)
    return path


@pytest.mark.parametrize("name", ["3f" * 32, "t.nc"])
def test_an_unknown_netcdf_x_names_the_dimensions(tmp_path: Path, name: str) -> None:
    local = _series_nc(tmp_path / name)
    with pytest.raises(UnprocessableError, match=r"'missing'.*Dimensions: time"):
        render_file_chart(
            "table", {"variable": "v", "x": "missing"}, {"data/t.nc": local}
        )


def test_a_netcdf_x_on_its_only_dimension_draws(tmp_path: Path) -> None:
    local = _series_nc(tmp_path / ("3f" * 32))
    render_file_chart("table", {"variable": "v", "x": "time"}, {"data/t.nc": local})


def _panels(tmp_path: Path, large: float) -> Path:
    path = tmp_path / "panels.csv"
    pd.DataFrame(
        {
            "panel": ["flow", "flow", "price", "price"],
            "hour": [0, 1, 0, 1],
            "value": [-3.0, 2.0, large, large / 2],
        }
    ).to_csv(path, index=False)
    return path


@pytest.mark.parametrize(("large", "axes"), [(12.0, "shared"), (12.1, "own")])
def test_panels_far_apart_in_size_get_their_own_axes(
    tmp_path: Path, large: float, axes: str
) -> None:
    payload = _table({"x": "hour"}, _panels(tmp_path, large), "line", facet="panel")
    assert _data(payload).encoding.facet_axes == axes


@pytest.mark.parametrize(("asked", "large"), [("own", 3.0), ("shared", 300.0)])
def test_facet_axes_follow_the_definition(
    tmp_path: Path, asked: str, large: float
) -> None:
    path = _panels(tmp_path, large)
    definition = parse_definition(
        {
            "source": "table",
            "form": "line",
            "query": {"x": "hour"},
            "files": [path.name],
            "facet": "panel",
            "facet_axes": asked,
        }
    )
    payload = render_definition(definition, bound_over("files", {path.name: path}))
    assert _data(payload).encoding.facet_axes == asked


def test_facet_axes_need_a_facet() -> None:
    with pytest.raises(UnprocessableError, match="facet_axes needs a facet"):
        parse_definition(
            {
                "source": "table",
                "query": {"x": "hour"},
                "files": ["panels.csv"],
                "facet_axes": "own",
            }
        )


def test_head_keeps_the_first_rows_after_filters_and_notes_the_cut(
    tmp_path: Path,
) -> None:
    payload = _table(
        {
            "x": "technology",
            "value": "cost",
            "filters": {"measure": "opex"},
            "head": 2,
        },
        _costs(tmp_path),
    )

    assert sorted(_data(payload).rows) == [["solar", 4.0], ["wind", 5.0]]
    assert payload.notes == ["first 2 of 3 rows"]


def test_head_above_the_row_count_adds_no_note(tmp_path: Path) -> None:
    payload = _table({"x": "technology", "value": "cost", "head": 10}, _costs(tmp_path))

    assert len(_data(payload).rows) == 3
    assert payload.notes == []


def test_head_below_one_is_refused(tmp_path: Path) -> None:
    with pytest.raises(UnprocessableError, match="head"):
        _table({"x": "technology", "value": "cost", "head": 0}, _costs(tmp_path))


def test_a_definition_without_head_dumps_without_the_key() -> None:
    definition = parse_definition(
        {"source": "table", "query": {"x": "a"}, "files": ["c.csv"]}
    )

    assert "head" not in definition.model_dump(mode="json")["query"]
