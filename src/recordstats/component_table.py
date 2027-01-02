"""The complete table of one component type, built and paged in DuckDB.

Its value columns are `c0`, `c1`, ..., so no network column clashes with `name`,
`scenario`, `row_no` or `series`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from recordstats.views import _quoted

if TYPE_CHECKING:
    from duckdb import DuckDBPyConnection

    from recordstats.reader import RecordReader
    from recordstats.views import RecordViews, TableField

# Bytes one cell of a kept table is estimated at; any other type is a number.
# A text cell adds its measured length.
_CELL_BYTES = {"BOOLEAN": 1, "VARCHAR": 16}
_NUMBER_BYTES = 8
_NAME_BYTES = 64
_SERIES_BYTES = 32


@dataclass(frozen=True)
class TableColumn:
    """One column of the complete table, `dtype` being a DuckDB type."""

    name: str
    dtype: str
    group: Literal["input", "result", "own"]
    unit: str | None
    description: str | None
    default: float | str | bool | None


@dataclass(frozen=True)
class ComponentPage:
    """One page of a complete table.

    `series` maps a column to the row positions whose `None` cell is a time series.
    `scenarios` holds the scenario of each row, `None` in a network without any.
    """

    columns: tuple[TableColumn, ...]
    names: list[str]
    scenarios: list[str] | None
    rows: list[tuple[Any, ...]]
    series: dict[str, list[int]]
    total: int


class _Params:
    """The named parameters of one statement."""

    def __init__(self) -> None:
        self.values: dict[str, object] = {}

    def __call__(self, value: object) -> str:
        """Bind `value` and return its placeholder."""
        name = f"p{len(self.values)}"
        self.values[name] = value
        return f"${name}"


def component_columns(reader: RecordReader, component: str) -> tuple[TableColumn, ...]:
    """Back `RecordReader.component_columns`."""
    return tuple(
        TableColumn(f.name, f.dtype, f.group, f.unit, f.description, f.default)
        for f in reader.views.table_fields(component)
    )


def component_page(  # noqa: PLR0913
    reader: RecordReader,
    component: str,
    *,
    offset: int,
    limit: int,
    sort_by: str | None,
    sort_dir: Literal["asc", "desc"],
    search: str | None,
    name_eq: str | None,
    text_chars: int | None,
) -> ComponentPage:
    """Back `RecordReader.component_page`."""
    views = reader.views
    fields = views.table_fields(component)
    params = _Params()
    source = _kept(reader, component, fields)
    if source is None:
        # Over the size limit: the same select, computed for this request.
        with views.lock:
            source = f"({_select(views, component, fields, params)}) t"

    where = []
    if name_eq is not None:
        where.append(f"name = {params(name_eq)}")
    if search:
        needle = params(search)
        where.append(
            "("
            + " OR ".join(
                f"contains(lower(CAST({c} AS VARCHAR)), lower({needle}))"
                for c in ["name", *(f"c{i}" for i in range(len(fields)))]
            )
            + ")"
        )
    filtered = f"FROM {source}" + (f" WHERE {' AND '.join(where)}" if where else "")
    total = int(reader.rows(f"SELECT count(*) {filtered}", params.values)[0][0])

    order = []
    physical = {"name": "name"} | {f.name: f"c{i}" for i, f in enumerate(fields)}
    if sort_by in physical:
        column = physical[sort_by]
        direction = "DESC" if sort_dir == "desc" else "ASC"
        if sort_by != "name":
            order.append(f"list_contains(series, {params(sort_by)})")
        order.append(f"{column} {direction} NULLS FIRST")
    order.append("row_no")

    def text(column: str) -> str:
        return column if text_chars is None else f"left({column}, {params(text_chars)})"

    cells = ", ".join(
        [
            text("name"),
            text("scenario"),
            "series",
            *(
                text(f"c{i}") if f.dtype == "VARCHAR" else f"c{i}"
                for i, f in enumerate(fields)
            ),
        ]
    )
    found = reader.rows(
        f"SELECT {cells} {filtered} ORDER BY {', '.join(order)} "
        f"LIMIT {params(limit)} OFFSET {params(offset)}",
        params.values,
    )

    series: dict[str, list[int]] = {}
    for position, row in enumerate(found):
        for name in row[2]:
            series.setdefault(name, []).append(position)
    return ComponentPage(
        columns=component_columns(reader, component),
        names=[str(row[0]) for row in found],
        scenarios=[str(row[1]) for row in found] if views.meta.scenarios else None,
        rows=[tuple(row[3:]) for row in found],
        series=series,
        total=total,
    )


def _kept(reader: RecordReader, component: str, fields: list[TableField]) -> str | None:
    """Return the record's table of `component`, `None` when it is too large."""
    views = reader.views

    def build(cursor: DuckDBPyConnection, table: str) -> None:
        params = _Params()
        with views.lock:
            select = _select(views, component, fields, params)
        cursor.execute(f"CREATE TABLE {table} AS {select}", params.values)

    # `row_no`, `name`, `scenario` and `series` beside the fields.
    row_bytes = (
        _NUMBER_BYTES
        + 2 * _NAME_BYTES
        + _SERIES_BYTES
        + sum(_CELL_BYTES.get(f.dtype, _NUMBER_BYTES) for f in fields)
    )
    if component not in views.text_bytes:
        views.text_bytes[component] = _text_bytes(reader, component, fields)
    return views.tables.kept(
        f"component_{component}",
        _row_count(reader, component),
        row_bytes,
        build,
        text_bytes=views.text_bytes[component],
    )


def _text_bytes(reader: RecordReader, component: str, fields: list[TableField]) -> int:
    """Return the bytes of every text cell of the table."""
    texts = [f for f in fields if f.dtype == "VARCHAR"]
    if not texts:
        return 0
    params = _Params()
    with reader.views.lock:
        select = _select(reader.views, component, texts, params)
    total = " + ".join(f"COALESCE(sum(strlen(c{i})), 0)" for i in range(len(texts)))
    return int(reader.rows(f"SELECT {total} FROM ({select}) t", params.values)[0][0])  # noqa: S608


def _row_count(reader: RecordReader, component: str) -> int:
    """Return members times scenarios."""
    view, _, ctype = reader.views.member_source(component)
    params = _Params()
    where = "" if ctype is None else f" WHERE ctype = {params(ctype)}"
    members = reader.rows(f"SELECT count(*) FROM {view}{where}", params.values)[0][0]  # noqa: S608
    return int(members) * max(len(reader.views.meta.scenarios), 1)


def _select(
    views: RecordViews, component: str, fields: list[TableField], params: _Params
) -> str:
    """Return the select making the table, to be called under the views' lock."""
    view, owner, ctype = views.member_source(component)
    scenarios = views.scenario_source()
    members = (
        f"SELECT t0.*, t0.{_quoted(owner)} AS _name, "  # noqa: S608
        f"{'NULL::VARCHAR' if scenarios is None else 's.scenario'} AS _scenario "
        f"FROM {view} t0"
        + ("" if scenarios is None else f" CROSS JOIN {scenarios} s")
        + ("" if ctype is None else f" WHERE t0.ctype = {params(ctype)}")
    )
    ctes: list[str] = []
    joins: list[str] = []
    cells: list[str] = []
    marks: list[str] = []
    for i, field in enumerate(fields):
        alias = f"j{i}"
        series = held = None
        if field.source == "property":
            value = f"t.{_quoted(field.name)}"
        elif field.source == "bus":
            ctes.append(
                f"{alias} AS (SELECT connection.entity AS k, bus AS value "  # noqa: S608
                f"FROM {views.connection_source()} "
                f"WHERE connection.port = {params(field.port)})"
            )
            joins.append(f"LEFT JOIN {alias} ON {alias}.k = t._name")
            value = f"{alias}.value"
        else:
            value, series, held = _attribute_join(
                views,
                field,
                alias,
                params,
                ctes,
                joins,
                stochastic=scenarios is not None,
            )
        cells.append(f"{_cell(field, value, held, series, params)} AS c{i}")
        if series is not None:
            marks.append(f"CASE WHEN {series} THEN {params(field.name)} END")
    listed = (
        f"list_filter([{', '.join(marks)}], lambda x: x IS NOT NULL)" if marks else "[]"
    )
    columns = [
        "row_number() OVER (ORDER BY t._member_order, t._scenario) AS row_no",
        "t._name AS name",
        "t._scenario AS scenario",
        f"CAST({listed} AS VARCHAR[]) AS series",
        *cells,
    ]
    head = f"WITH {', '.join(ctes)} " if ctes else ""
    return f"{head}SELECT {', '.join(columns)} FROM ({members}) t {' '.join(joins)}"  # noqa: S608


def _attribute_join(
    views: RecordViews,
    field: TableField,
    alias: str,
    params: _Params,
    ctes: list[str],
    joins: list[str],
    *,
    stochastic: bool,
) -> tuple[str, str | None, str]:
    """Join the frame of `field` and return its value, series test and row test."""
    view, owner, present = views.attribute_source(field.record)
    key, where = _quoted(owner), ""
    if owner == "connection":
        key = "connection.entity"
        where = f" WHERE connection.port = {params(field.port)}"
    scenario = "scenario" if "scenario" in present else "NULL::VARCHAR"
    varies = "snapshot" in present
    if varies:
        select = (
            f"SELECT {key} AS k, {scenario} AS scenario, "  # noqa: S608
            "bool_or(snapshot IS NOT NULL) AS varying, "
            "any_value(value) FILTER (WHERE snapshot IS NULL) AS value "
            f"FROM {view}{where} GROUP BY ALL"
        )
    else:
        select = f"SELECT {key} AS k, {scenario} AS scenario, value FROM {view}{where}"  # noqa: S608
    ctes.append(f"{alias} AS MATERIALIZED ({select})")
    # Shared and scenario rows join apart, so no member is doubled.
    joins.append(
        f"LEFT JOIN {alias} ON {alias}.k = t._name AND {alias}.scenario IS NULL"
    )

    def picked(column: str) -> str:
        return f"{alias}.{column}"

    held = f"{alias}.k IS NOT NULL"
    if stochastic and "scenario" in present:
        joins.append(
            f"LEFT JOIN {alias} {alias}s ON {alias}s.k = t._name "
            f"AND {alias}s.scenario = t._scenario"
        )

        def picked(column: str) -> str:
            return (
                f"CASE WHEN {alias}s.k IS NULL THEN {alias}.{column} "
                f"ELSE {alias}s.{column} END"
            )

        held = f"COALESCE({alias}s.k, {alias}.k) IS NOT NULL"

    series = f"COALESCE({picked('varying')}, FALSE)" if varies else None
    return picked("value"), series, held


def _cell(
    field: TableField,
    value: str,
    held: str | None,
    series: str | None,
    params: _Params,
) -> str:
    """Return the cell, the stored value, else the default, `NULL` for a series."""
    cell = f"CAST({value} AS {field.dtype})"
    # With `held`, the default fills only a missing row, never a stored empty value.
    if field.default is not None:
        default = f"CAST({params(field.default)} AS {field.dtype})"
        cell = (
            f"COALESCE({cell}, {default})"
            if held is None
            else f"CASE WHEN {held} THEN {cell} ELSE {default} END"
        )
    if field.dtype == "DOUBLE":
        cell = f"CASE WHEN isnan({cell}) THEN NULL ELSE {cell} END"
    if series is not None:
        cell = f"CASE WHEN {series} THEN NULL ELSE {cell} END"
    return cell
