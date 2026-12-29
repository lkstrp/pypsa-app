"""The source protocol's hooks: every registered source titles and lints its own
definition, and `render.py` holds no per-source branch.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import (
    ChartDefinition,
    ChartLint,
    ChartPayload,
    ChartRenderResponse,
    Encoding,
    SeriesSpec,
    TableData,
)
from pypsa_app.backend.services.charts import render
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.charts.lint import refuse_unmatched_patch, table_lint
from pypsa_app.backend.services.charts.registry import lint_of, title_of


def test_render_has_no_isinstance_and_imports_no_variant() -> None:
    text = Path(render.__file__).read_text()
    assert "isinstance(" not in text
    assert not re.search(
        r"^\s*(?:from .* )?import .*\b\w+Chart\b|^\s+\w+Chart,?\s*$", text, re.MULTILINE
    )


def _definition(
    source: str, form: str | None, query: dict[str, object], networks: list[str]
) -> ChartDefinition:
    body: dict[str, object] = {"source": source, "query": query, "networks": networks}
    if form is not None:
        body["form"] = form
    return parse_definition(body)


def test_title_of_asks_the_source() -> None:
    compare = _definition(
        "compare", "lines", {"metric": "prices", "bus_carrier": "AC"}, ["a", "b"]
    )
    assert title_of(compare) == "Prices duration curve"
    statistics = _definition("statistics", "bar", {"metric": "optimal_capacity"}, ["a"])
    assert title_of(statistics) == "Optimal capacity"
    dispatch = _definition("dispatch", "storage", {"carrier": "battery"}, ["a"])
    assert title_of(dispatch) == "Battery dispatch"


def _table(layout: str, *, secondary: bool) -> TableData:
    specs = {"S": SeriesSpec(axis="secondary", unit="GWh")} if secondary else {}
    enc = Encoding(
        x="t",
        series="series",
        series_specs=specs,
        layout=layout,
    )
    return TableData(
        columns=["t", "series", "value"],
        rows=[["0", "P", 1.0], ["0", "S", 2.0], ["1", "P", 1.0]],
        encoding=enc,
    )


@pytest.mark.parametrize(
    ("layout", "secondary", "panels"),
    [("stacked", True, 2), ("stacked", False, 1), ("overlay", True, 1)],
)
def test_table_panels_follow_the_layout(
    layout: str, secondary: object, panels: int
) -> None:
    table = _table(layout, secondary=bool(secondary))
    lint = table_lint(ChartPayload(data=table, unit="MW"))
    assert (lint.panels, lint.series_count, lint.points) == (panels, 2, 3)
    assert lint.facet is None


def test_lint_of_dispatch_reads_the_table() -> None:
    definition = _definition("dispatch", "storage", {"carrier": "battery"}, ["a"])
    lint = lint_of(
        definition, ChartPayload(data=_table("stacked", secondary=True), unit="MW")
    )
    assert (lint.series, lint.panels) == ("series", 2)


def test_a_named_table_lint_lists_its_series_in_row_order() -> None:
    payload = ChartPayload(data=_table("overlay", secondary=False), unit="MW")
    assert table_lint(payload, named=True).series_names == ["P", "S"]
    assert table_lint(payload).series_names is None


def test_a_table_without_a_series_column_names_its_one_series() -> None:
    table = TableData(
        columns=["t", "value"], rows=[["0", 1.0]], encoding=Encoding(x="t")
    )
    lint = table_lint(ChartPayload(data=table, unit="MW"), named=True)
    assert lint.series_names == ["total"]


def _written(
    source: str, patch: dict[str, object], names: list[str] | None
) -> ChartRenderResponse:
    definition = parse_definition(
        {"source": source, "query": {}, "networks": ["a"], "echarts": patch}
    )
    return ChartRenderResponse(
        definition=definition,
        data=_table("overlay", secondary=False),
        networks=[],
        title="t",
        lint=ChartLint(
            x="t",
            series="series",
            series_count=2,
            points=3,
            unit="MW",
            notes=[],
            facet=None,
            panels=1,
            series_names=names,
        ),
    )


def test_a_patch_naming_a_series_the_chart_lacks_is_refused() -> None:
    dead = {"series": [{"name": "AC", "lineStyle": {"width": 6}}]}
    with pytest.raises(UnprocessableError) as refusal:
        refuse_unmatched_patch(_written("dispatch", dead, ["P", "S"]))
    assert str(refusal.value) == (
        "echarts.series[0]: this chart draws no series named 'AC'; its series are P, S"
    )
    with pytest.raises(UnprocessableError, match="no series a patch can name"):
        refuse_unmatched_patch(_written("dispatch", dead, []))


def test_a_patch_that_matches_or_cannot_be_checked_passes() -> None:
    patch = {"series": [{"name": "P", "lineStyle": {"width": 6}}]}
    refuse_unmatched_patch(_written("dispatch", patch, ["P", "S"]))
    refuse_unmatched_patch(_written("dispatch", patch, None))
    refuse_unmatched_patch(_written("dispatch", {"animation": False}, ["P"]))


def test_a_long_series_name_is_matched_whole_and_listed_cut() -> None:
    name = "s" * 300
    refuse_unmatched_patch(
        _written("dispatch", {"series": [{"name": name}]}, [name, "S"])
    )

    with pytest.raises(UnprocessableError) as refusal:
        refuse_unmatched_patch(
            _written("dispatch", {"series": [{"name": "AC"}]}, [name, "S"])
        )
    assert str(refusal.value).endswith("its series are " + "s" * 199 + "\u2026, S")
