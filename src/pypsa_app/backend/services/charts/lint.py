"""What a payload draws, one helper per data kind.

The helpers serve the sources' `lint` hooks, and the check of a written `echarts`
patch against it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import (
    ChartLint,
    GeoData,
    GeometryData,
    GraphData,
    GridData,
    SankeyData,
    TableData,
    TreeData,
)
from pypsa_app.backend.services.charts.limits import MAX_PANELS
from pypsa_app.backend.utils.text import cut

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pypsa_app.backend.schemas.charts import (
        ChartPayload,
        ChartRenderResponse,
        TreeNode,
    )

__all__ = [
    "geo_lint",
    "geometry_lint",
    "graph_lint",
    "grid_lint",
    "refuse_unmatched_patch",
    "sankey_lint",
    "table_lint",
    "tree_lint",
]


def _lint(  # noqa: PLR0913 the fields of a lint
    payload: ChartPayload,
    *,
    series_count: int,
    points: int,
    notes: Sequence[str] = (),
    x: str | None = None,
    series: str | None = None,
    facet: str | None = None,
    panels: int = 1,
    series_names: list[str] | None = None,
) -> ChartLint:
    return ChartLint(
        x=x,
        series=series,
        series_count=series_count,
        points=points,
        unit=payload.unit,
        notes=[*payload.notes, *notes],
        facet=facet,
        panels=panels,
        series_names=series_names,
    )


def _distinct(table: TableData, column: str | None) -> int:
    """How many values `column` takes over the rows, 1 without the column."""
    if column is None:
        return 1
    at = table.columns.index(column)
    return len({row[at] for row in table.rows})


# What the client calls the one series of a table without a series column.
LONE_SERIES = "total"


def _series_names(table: TableData) -> list[str]:
    """Return the names the client gives a table's series.

    These are the series column's values in row order, or the one name of a table
    without the column.
    """
    column = table.encoding.series
    if column is None:
        return [LONE_SERIES]
    at = table.columns.index(column)
    return list(dict.fromkeys(str(row[at]) for row in table.rows))


def table_lint(
    payload: ChartPayload,
    facet: str | None = None,
    notes: Sequence[str] = (),
    *,
    named: bool = False,
) -> ChartLint:
    """Return a table's encoding counted as series, rows and panels.

    `named` says the form draws one series per series value under that value's
    name, so the lint can list the names a patch may match.
    """
    data = payload.data
    assert isinstance(data, TableData)  # noqa: S101 the source's kind
    enc = data.encoding
    panels = 1
    extra = list(notes)
    if facet is not None:
        panels = _distinct(data, facet)
        extra.append(
            f"{panels} panels by {facet} (at most {MAX_PANELS}); "
            f"each panel: x={enc.x}, series={enc.series}"
        )
    elif enc.layout == "stacked" and any(
        spec.axis == "secondary" for spec in enc.series_specs.values()
    ):
        panels = 2
    return _lint(
        payload,
        series_count=_distinct(data, enc.series),
        points=len(data.rows),
        notes=extra,
        x=enc.x,
        series=enc.series,
        facet=facet,
        panels=panels,
        series_names=_series_names(data) if named else None,
    )


def sankey_lint(payload: ChartPayload) -> ChartLint:
    """Nodes as series, links as points."""
    data = payload.data
    assert isinstance(data, SankeyData)  # noqa: S101 the source's kind
    return _lint(payload, series_count=len(data.nodes), points=len(data.links))


def _leaves(node: TreeNode) -> int:
    if not node.children:
        return 1
    return sum(_leaves(child) for child in node.children)


def tree_lint(payload: ChartPayload) -> ChartLint:
    """Return the leaves, as both series and points."""
    data = payload.data
    assert isinstance(data, TreeData)  # noqa: S101 the source's kind
    leaves = _leaves(data.root)
    return _lint(payload, series_count=leaves, points=leaves)


def graph_lint(payload: ChartPayload) -> ChartLint:
    """Nodes as series, edges as points."""
    data = payload.data
    assert isinstance(data, GraphData)  # noqa: S101 the source's kind
    return _lint(payload, series_count=len(data.nodes), points=len(data.edges))


def geo_lint(payload: ChartPayload) -> ChartLint:
    """Pies as series, slices as points."""
    data = payload.data
    assert isinstance(data, GeoData)  # noqa: S101 the source's kind
    return _lint(
        payload,
        series_count=len(data.pies),
        points=sum(len(pie.slices) for pie in data.pies),
    )


def grid_lint(payload: ChartPayload) -> ChartLint:
    """One series, the filled cells as points."""
    data = payload.data
    assert isinstance(data, GridData)  # noqa: S101 the source's kind
    return _lint(
        payload,
        series_count=1,
        points=sum(v is not None for row in data.values for v in row),
    )


def geometry_lint(payload: ChartPayload) -> ChartLint:
    """Return the distinct categories as series, the features as points."""
    data = payload.data
    assert isinstance(data, GeometryData)  # noqa: S101 the source's kind
    if data.category is None:
        categories = 1
    else:
        seen = {(f.get("properties") or {}).get(data.category) for f in data.features}
        categories = max(len(seen), 1)
    return _lint(payload, series_count=categories, points=len(data.features))


# The most series names a refusal lists.
_NAMES_SHOWN = 24
_NAME_CHARS = 200


def refuse_unmatched_patch(response: ChartRenderResponse) -> None:
    """Refuse an `echarts` patch that would be saved and change nothing.

    The client matches a patch's series by name and drops what matches nothing.
    Asked where a definition is written (a chart made in chat, a figure placed
    on a board), never where a stored one is drawn. A chart whose lint names no
    series is not checked.
    """
    patch = response.definition.echarts
    names = response.lint.series_names
    if not patch or names is None:
        return
    series = patch.get("series")
    entries = series if isinstance(series, list) else [series]
    for i, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        if entry.get("name") not in names:
            have = (
                "its series are "
                + ", ".join(cut(n, _NAME_CHARS) for n in names[:_NAMES_SHOWN])
                if names
                else "it has no series a patch can name"
            )
            msg = (
                f"echarts.series[{i}]: this chart draws no series named "
                f"{entry.get('name')!r}; {have}"
            )
            raise UnprocessableError(msg)
