"""Rendering a table definition, the rows of a query, cut at `MAX_TABLE_ROWS`."""

from __future__ import annotations

import asyncio
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import ChartNetwork, Encoding
from pypsa_app.backend.schemas.tables import (
    MAX_TABLE_COLUMNS,
    MAX_TABLE_ROWS,
    StatisticsTable,
    TableColumn,
    TableRenderResponse,
)
from pypsa_app.backend.services.charts.bind import bind, materialize
from pypsa_app.backend.services.charts.cache import cached_payload
from pypsa_app.backend.services.charts.currency import letter_currency, letter_notes
from pypsa_app.backend.services.charts.encoding import (
    TIME_COLUMNS,
    VALUE,
    cell,
    collapse_component,
    empty_statistic,
)
from pypsa_app.backend.services.charts.inputs.kinds import NETCDF
from pypsa_app.backend.services.charts.inputs.readers import (
    apply_filters,
    local_path,
    need,
    read_frame,
)
from pypsa_app.backend.services.charts.inputs.table import netcdf_rows
from pypsa_app.backend.services.charts.sources.statistics import (
    power_unit,
    query_statistics,
)
from pypsa_app.backend.services.networks.records import network_name

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.tables import FileTable, TableDefinition
    from pypsa_app.backend.services.charts.bound import Bound

__all__ = ["check_table", "render_table_request", "table_title"]


def _is_netcdf(path: str) -> bool:
    return PurePosixPath(path).suffix.lower() in NETCDF


def check_table(definition: TableDefinition) -> None:
    """Refuse a query its file cannot answer, before reading anything."""
    if isinstance(definition, StatisticsTable):
        return
    query = definition.query
    if query.columns is not None and len(set(query.columns)) != len(query.columns):
        msg = "`columns` names a column twice"
        raise UnprocessableError(msg)
    if _is_netcdf(definition.files[0]):
        return
    if query.variable is not None or query.reduce:
        msg = "`variable` and `reduce` are for a NetCDF file, not a CSV"
        raise UnprocessableError(msg)


def table_title(definition: TableDefinition) -> str:
    """Return the statistic, or the file's variable or name."""
    if isinstance(definition, StatisticsTable):
        words = definition.query.metric.replace("_", " ")
        return words[:1].upper() + words[1:]
    return definition.query.variable or PurePosixPath(definition.files[0]).name


def _cell(value: object) -> str | float | bool | None:
    if isinstance(value, bool | np.bool_):
        return bool(value)
    return cell(value)


def _shortest(column: pd.Series) -> pd.Series:
    """Widen float32 and float16 to the shortest decimal that round-trips them."""
    dtype = column.dtype
    if not isinstance(dtype, np.dtype) or dtype.kind != "f":
        return column
    if dtype.itemsize >= np.float64().itemsize:
        return column
    decimals = column.to_numpy().astype(str).astype(float)
    return pd.Series(decimals, index=column.index, name=column.name)


def _response(
    definition: TableDefinition,
    frame: pd.DataFrame,
    unit: str | None,
    notes: list[str],
) -> TableRenderResponse:
    types = pd.api.types
    columns = [
        TableColumn(
            name=str(name),
            numeric=types.is_numeric_dtype(dtype) and not types.is_bool_dtype(dtype),
        )
        for name, dtype in frame.dtypes.items()
    ]
    head = frame.head(MAX_TABLE_ROWS).apply(_shortest)
    return TableRenderResponse(
        title=table_title(definition),
        columns=columns,
        rows=[
            [_cell(v) for v in row] for row in head.itertuples(index=False, name=None)
        ],
        total_rows=len(frame),
        unit=unit,
        notes=notes,
        networks=[],
    )


def _statistics(definition: StatisticsTable, bound: Bound) -> TableRenderResponse:
    params = definition.query
    records = list(bound.locals.values())
    query, result = query_statistics(params, records, list(bound.locals))
    if result.frame.empty:
        raise UnprocessableError(empty_statistic(query))
    frame = collapse_component(result.frame, query, strict=False)
    if len(records) == 1:
        frame = frame.drop(columns="network", errors="ignore")
    frame = frame.rename(columns={VALUE: params.metric})
    enc = Encoding(time=bool(set(TIME_COLUMNS) & set(frame.columns)))
    unit = power_unit(result.unit, params, enc)
    return _response(
        definition,
        frame,
        letter_currency(unit, records),
        letter_notes(list(result.notes), records),
    )


def _file_rows(definition: FileTable, bound: Bound) -> TableRenderResponse:
    shown, query = definition.files[0], definition.query
    path = local_path(bound.locals, shown)
    if _is_netcdf(shown):
        frame = netcdf_rows(path, shown, query.variable, query.reduce, query.filters)
    else:
        frame = apply_filters(read_frame(path, shown), query.filters)
    if query.columns is not None:
        need(frame, *query.columns)
        frame = frame[query.columns]
    if frame.empty:
        msg = f"no rows of {shown} remain after filtering"
        raise UnprocessableError(msg)
    if len(frame.columns) > MAX_TABLE_COLUMNS:
        msg = (
            f"{shown} has {len(frame.columns)} columns to show, above the "
            f"{MAX_TABLE_COLUMNS} limit; name fewer in `columns`"
        )
        raise UnprocessableError(msg)
    return _response(definition, frame, None, [])


def _render(definition: TableDefinition, bound: Bound) -> TableRenderResponse:
    """Return the table through the cache, with its networks' current names."""

    def draw(pinned: Bound) -> TableRenderResponse:
        if isinstance(definition, StatisticsTable):
            return _statistics(definition, pinned)
        return _file_rows(definition, pinned)

    response = cached_payload(
        definition.model_dump(mode="json"),
        bound,
        draw,
        model=TableRenderResponse,
        prefix="table",
    )
    if bound.binds != "records":
        return response
    networks = [
        ChartNetwork(id=path, name=network_name(bound.locals[path], path))
        for path in bound.paths
    ]
    return response.model_copy(update={"networks": networks})


async def render_table_request(
    db: Session, project: Project, definition: TableDefinition
) -> TableRenderResponse:
    """`definition` drawn off the event loop, fetching files through the door.

    A file the hub cannot serve raises the door's `FileStateError`.
    """
    check_table(definition)
    bound = await asyncio.to_thread(bind, db, project, definition)
    bound = await materialize(db, project, bound)
    return await asyncio.to_thread(_render, definition, bound)
