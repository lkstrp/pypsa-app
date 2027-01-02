"""Paged reads of a component's static table, for the network component route."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.network import ColumnAttribute, ComponentDataResponse
from pypsa_app.backend.utils.serializers import clean_float, is_nonfinite_float
from recordstats import open_record

if TYPE_CHECKING:
    from pathlib import Path

    from recordstats import TableColumn

MAX_COLUMNS = 200
MAX_CELL_CHARS = 500

# The table client switches on `bool` and on an `int`/`float` prefix, so the
# dtype strings are pandas' spelling of DuckDB's types.
_DTYPE_NAMES = {
    "BOOLEAN": "bool",
    "BIGINT": "int64",
    "DOUBLE": "float64",
    "TIMESTAMP": "datetime64[ns]",
    "VARCHAR": "object",
}


def component_page(  # noqa: PLR0913
    record_path: Path,
    component: str,
    *,
    offset: int,
    limit: int,
    sort_by: str | None = None,
    sort_dir: Literal["asc", "desc"] = "asc",
    search: str | None = None,
    name_eq: str | None = None,
) -> ComponentDataResponse:
    """One page of `component`'s complete table, read out of the record.

    A text cell longer than `MAX_CELL_CHARS` comes back cut, ending in `…`.

    Raises `ComponentNotFoundError` for a component type the record does not hold,
    and `UnprocessableError` for a table wider than `MAX_COLUMNS`.
    """
    with open_record(record_path) as reader:
        columns = reader.component_columns(component)
        if len(columns) > MAX_COLUMNS:
            msg = (
                f"The {component} table has {len(columns)} columns, "
                f"more than the limit of {MAX_COLUMNS}."
            )
            raise UnprocessableError(msg)
        page = reader.component_page(
            component,
            offset=offset,
            limit=limit,
            sort_by=sort_by,
            sort_dir=sort_dir,
            search=search,
            name_eq=name_eq,
            # One over the limit, so `_cut` can tell a cut.
            text_chars=MAX_CELL_CHARS + 1,
        )
        description = reader.component_description(component)
    return ComponentDataResponse(
        component=component,
        description=description,
        attributes={column.name: _attribute(column) for column in page.columns},
        columns=[column.name for column in page.columns],
        dtypes={column.name: _DTYPE_NAMES[column.dtype] for column in page.columns},
        index=[_cut(name) for name in page.names],
        scenarios=(
            None
            if page.scenarios is None
            else [_cut(scenario) for scenario in page.scenarios]
        ),
        data=[[_cell(value) for value in row] for row in page.rows],
        series=page.series,
        total=page.total,
        offset=offset,
        limit=limit,
    )


def _cut(text: str) -> str:
    return text[:MAX_CELL_CHARS] + "…" if len(text) > MAX_CELL_CHARS else text


def _cell(value: object) -> object:
    """Return a table value as the page sends it."""
    if isinstance(value, str):
        return _cut(value)
    return None if is_nonfinite_float(value) else value


def _attribute(column: TableColumn) -> ColumnAttribute:
    default = column.default
    if isinstance(default, int | float) and not isinstance(default, bool):
        default = clean_float(default)
    return ColumnAttribute(
        group=column.group,
        unit=column.unit,
        description=column.description,
        default=default,
    )
