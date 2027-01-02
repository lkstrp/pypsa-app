"""The style block and the allowlisted `echarts` patch on every definition."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.chart_style import (
    _COLOUR_RE,
    check_patch,
    is_colour,
)
from pypsa_app.backend.services.charts.definition import parse_definition
from tests.support.cpu import best_cpu_ms

PATCHES: dict[str, Any] = json.loads(
    (Path(__file__).parents[3] / "fixtures" / "echarts_patches.json").read_text()
)
GRID: dict[str, Any] = {
    "source": "grid",
    "files": ["inputs/era5.nc"],
    "query": {"variable": "t2m", "x": "lon", "y": "lat"},
}
GEOMETRY: dict[str, Any] = {
    "source": "geometry",
    "files": ["inputs/regions.geojson", "inputs/costs.csv"],
    "query": {
        "value": "cost",
        "join": {"file": "inputs/costs.csv", "on": "name", "value": "cost"},
    },
}
TABLE: dict[str, Any] = {
    "source": "table",
    "files": ["inputs/costs.csv"],
    "query": {"variable": "cost", "x": "technology"},
}
STATS: dict[str, Any] = {
    "source": "statistics",
    "form": "line",
    "query": {"metric": "installed_capacity", "groupby": ["carrier"]},
    "networks": ["a"],
}
VARIANTS: dict[str, dict[str, Any]] = {
    "statistics": STATS,
    "compare": {
        "source": "compare",
        "query": {"metric": "installed_capacity", "by": "carrier"},
        "networks": ["a", "b"],
    },
    "attribute": {
        "source": "attribute",
        "query": {"component": "Generator", "attribute": "p_nom"},
        "networks": ["a"],
    },
    "dispatch": {"source": "dispatch", "query": {}, "networks": ["a"]},
    "sankey": {"source": "sankey", "query": {}, "networks": ["a"]},
    "cost_treemap": {"source": "cost_treemap", "query": {}, "networks": ["a"]},
    "capacity_map": {"source": "capacity_map", "query": {}, "networks": ["a"]},
    "conversion_graph": {"source": "conversion_graph", "query": {}, "networks": ["a"]},
    "grid": GRID,
    "geometry": GEOMETRY,
    "table": TABLE,
}


def _with(raw: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {**raw, **extra}


@pytest.mark.parametrize("source", VARIANTS)
def test_a_style_block_parses_on_every_variant(source: str) -> None:
    style = {
        "colors": {"Wind": "blue"},
        "axes": {"y": {"min": 0, "log": False}},
        "sort": "desc",
        "series_order": ["Wind", "Solar"],
        "legend": "right",
        "height": 480,
    }
    definition = parse_definition(_with(VARIANTS[source], style=style))
    assert definition.style is not None
    assert definition.style.height == 480


def test_an_unknown_style_key_is_named() -> None:
    with pytest.raises(UnprocessableError, match=r"style\.glow"):
        parse_definition(_with(STATS, style={"glow": True}))


def test_a_height_over_the_cap_is_refused() -> None:
    with pytest.raises(UnprocessableError, match=r"style\.height"):
        parse_definition(_with(STATS, style={"height": 1200}))


def test_lines_on_a_heatmap_name_the_forms_that_take_them() -> None:
    raw = _with(STATS, form="heatmap", style={"lines": [{"value": 5}]})
    with pytest.raises(UnprocessableError, match=r"lines works on the forms \['bar'"):
        parse_definition(raw)


def test_lines_parse_on_a_form_that_takes_them() -> None:
    definition = parse_definition(
        _with(STATS, style={"lines": [{"value": 5, "label": "cap"}]})
    )
    assert definition.style.lines[0].axis == "y"


def test_a_string_line_value_needs_the_x_axis() -> None:
    line = {"value": "2030-01-01", "axis": "y"}
    with pytest.raises(UnprocessableError, match="string"):
        parse_definition(_with(STATS, style={"lines": [line]}))
    line["axis"] = "x"
    parse_definition(_with(STATS, style={"lines": [line]}))


@pytest.mark.parametrize(
    "colour",
    ["steelblue", "Red", "#fff", "#1a2b3c", "#1a2b3c80", "rgb(1, 2, 3)",
     "rgba(1,2,3,0.5)", "hsl(120, 50%, 50%)", "hsla(120,50%,50%,.3)",
     "rgb(1.,2,3)"],
)  # fmt: skip
def test_colours_pass(colour: str) -> None:
    assert is_colour(colour)
    parse_definition(_with(STATS, style={"colors": {"Wind": colour}}))


@pytest.mark.parametrize("colour", [
    "url(x)", "bluish", "#12", "rgb(a)", "",
    "rgb(\u0661,\u0662,\u0663)",  # Arabic-Indic digits
])  # fmt: skip
def test_bad_colours_are_refused(colour: str) -> None:
    assert not is_colour(colour)
    with pytest.raises(UnprocessableError, match=r"style\.colors"):
        parse_definition(_with(STATS, style={"colors": {"Wind": colour}}))


def test_a_colour_over_64_characters_is_refused() -> None:
    longest = "rgb(1,2,3" + " " * 54 + ")"
    assert len(longest) == 64
    too_long = longest.replace(")", " )")

    parse_definition(_with(STATS, style={"colors": {"Wind": longest}}))
    parse_definition(
        _with(
            STATS, echarts={"series": [{"name": "a", "itemStyle": {"color": longest}}]}
        )
    )
    with pytest.raises(UnprocessableError, match=r"style\.colors"):
        parse_definition(_with(STATS, style={"colors": {"Wind": too_long}}))
    with pytest.raises(UnprocessableError, match=r"itemStyle\.color"):
        parse_definition(
            _with(
                STATS,
                echarts={"series": [{"name": "a", "itemStyle": {"color": too_long}}]},
            )
        )


def test_an_unclosed_colour_is_refused_in_linear_time() -> None:
    worst = "rgb(" + ",".join(["1" * 14] * 4) + "1"
    assert len(worst) == 64
    assert not is_colour(worst)
    assert best_cpu_ms(lambda: is_colour(worst)) < 50
    # The cap alone would hide a backtracking pattern, so time one past it.
    past_the_cap = "rgb(" + ",".join(["1" * 40] * 4)
    assert best_cpu_ms(lambda: _COLOUR_RE.fullmatch(past_the_cap)) < 50


@pytest.mark.parametrize("case", PATCHES["accepted"], ids=lambda c: c["name"])
def test_an_accepted_patch_parses(case: dict[str, Any]) -> None:
    assert parse_definition(_with(STATS, echarts=case["patch"])).echarts


@pytest.mark.parametrize("case", PATCHES["refused"], ids=lambda c: c["name"])
def test_a_refused_patch_names_its_path(case: dict[str, Any]) -> None:
    with pytest.raises(UnprocessableError) as err:
        parse_definition(_with(STATS, echarts=case["patch"]))
    assert f"echarts.{case['path']}:" in str(err.value)


def test_a_5kb_patch_is_refused() -> None:
    patch = {"series": [{"name": "x" * 5000}]}
    with pytest.raises(
        UnprocessableError, match=r"patch is \d+ bytes, the cap is 4096"
    ):
        parse_definition(_with(STATS, echarts=patch))


def test_check_patch_names_the_first_offender() -> None:
    with pytest.raises(ValueError, match=r"^echarts\.legend: "):
        check_patch({"legend": {}, "animation": "x"})
