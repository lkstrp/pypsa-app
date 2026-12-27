"""The `table` source: a CSV or NetCDF input file as a cartesian table."""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Final, Literal

import pandas as pd

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import (
    MAX_SERIES,
    ChartLint,
    ChartPayload,
    Encoding,
    TableChart,
)
from pypsa_app.backend.services.charts.bound import Bound
from pypsa_app.backend.services.charts.encoding import (
    VALUE,
    check_facet_column,
    table_data,
)
from pypsa_app.backend.services.charts.inputs.kinds import NETCDF
from pypsa_app.backend.services.charts.inputs.readers import (
    apply_filters,
    local_path,
    need,
    open_dataset,
    read_frame,
    reduce_dim,
)
from pypsa_app.backend.services.charts.limits import require_within_row_limit
from pypsa_app.backend.services.charts.lint import table_lint
from pypsa_app.backend.services.charts.titles import default_title

if TYPE_CHECKING:
    from pathlib import Path

    import xarray as xr

    from pypsa_app.backend.schemas.chart_inputs import TableQuery

# Panels whose largest values are further apart than this get their own axes.
OWN_AXES_ABOVE: Final = 4.0


def _columns(frame: pd.DataFrame) -> str:
    return ", ".join(map(str, frame.columns))


def _netcdf_frame(
    path: Path, shown: str, query: TableQuery, keep: set[str]
) -> tuple[pd.DataFrame, list[str]]:
    with open_dataset(path, shown) as ds:
        names = [str(v) for v in ds.data_vars]
        variable = query.variable
        if variable is None:
            if len(names) != 1:
                msg = f"set `variable`. Variables: {', '.join(names)}"
                raise UnprocessableError(msg)
            variable = names[0]
        elif variable not in names:
            msg = f"unknown variable {variable!r}. Variables: {', '.join(names)}"
            raise UnprocessableError(msg)
        da: xr.DataArray = ds[variable]
        dims = [str(d) for d in da.dims]
        # Checked before reducing, as a key outside the dims reduces da to a scalar.
        unknown = sorted(keep - {*dims, variable})
        if unknown:
            msg = (
                f"unknown dimension {unknown[0]!r} of {variable}. "
                f"Dimensions: {', '.join(dims)}"
            )
            raise UnprocessableError(msg)
        for dim in query.reduce:
            if dim not in dims or dim in keep:
                msg = (
                    f"unknown dimension {dim!r} to reduce. "
                    f"Dimensions: {', '.join(d for d in dims if d not in keep)}"
                )
                raise UnprocessableError(msg)
        notes: list[str] = []
        for dim in [d for d in dims if d not in keep]:
            how = query.reduce.get(dim)
            if how is None:
                notes.append(f"{dim}: first of {da.sizes[dim]}")
                how = "first"
            da = reduce_dim(da, dim, how)
        da = da.load()
    frame = da.to_series().reset_index() if da.ndim else da.to_frame().reset_index()
    return frame.rename(columns={da.name or variable: variable}), notes


def _value_column(frame: pd.DataFrame, query: TableQuery, used: set[str]) -> str:
    if query.value is not None:
        need(frame, query.value)
        return query.value
    numeric = [
        str(c)
        for c in frame.columns
        if c not in used and pd.api.types.is_numeric_dtype(frame[c])
    ]
    if len(numeric) != 1:
        msg = (
            "set `value`: the numeric columns outside x, series and facet are "
            f"{', '.join(numeric) or 'none'}. Columns: {_columns(frame)}"
        )
        raise UnprocessableError(msg)
    return numeric[0]


def _is_time(values: pd.Series) -> bool:
    if values.empty:
        return False
    if pd.api.types.is_datetime64_any_dtype(values):
        return bool(values.notna().all())
    if not pd.api.types.is_string_dtype(values) and values.dtype != object:
        return False
    if not values.map(lambda v: isinstance(v, str)).all():
        return False
    try:
        pd.to_datetime(values, format="ISO8601")
    except (ValueError, TypeError):
        return False
    return True


def _facet_axes(frame: pd.DataFrame, facet: str) -> Literal["shared", "own"]:
    """Return one value axis for all panels, unless their sizes are too far apart.

    That is, too far apart to read on it: panels of different measures, or of one large
    and one small member.
    """
    sizes = frame[VALUE].abs().groupby(frame[facet], dropna=False, sort=False).max()
    sizes = sizes[sizes > 0]
    if sizes.empty or sizes.max() <= OWN_AXES_ABOVE * sizes.min():
        return "shared"
    return "own"


class TableSource:
    """A file's table columns as bars, lines, areas or a heatmap."""

    name: Final = "table"
    binds: Final = "files"

    def render(self, definition: TableChart, bound: Bound) -> ChartPayload:
        """Read, reduce, filter and aggregate the bound file into a table."""
        query, facet = definition.query, definition.facet
        if definition.form == "heatmap" and query.series is None:
            msg = "a heatmap needs a series: name the column on its rows"
            raise UnprocessableError(msg)
        shown = definition.files[0]
        path = local_path(bound.locals, shown)
        # The suffix of the workdir path, as a store copy is named by its hash.
        netcdf = PurePosixPath(shown).suffix.lower() in NETCDF
        if query.variable is not None and not netcdf:
            msg = "`variable` names a NetCDF variable; a CSV plots its `value` column"
            raise UnprocessableError(msg)
        notes: list[str] = []
        keys = [k for k in (query.x, query.series, facet) if k is not None]
        if netcdf:
            frame, notes = _netcdf_frame(path, shown, query, set(keys))
        else:
            frame = read_frame(path, shown)
        need(frame, *keys)
        frame = apply_filters(frame, query.filters)
        if frame.empty:
            msg = f"no rows of {shown} remain after filtering"
            raise UnprocessableError(msg)
        if query.head is not None and len(frame) > query.head:
            notes.append(f"first {query.head} of {len(frame)} rows")
            frame = frame.head(query.head)
        value = _value_column(frame, query, set(keys))
        if not pd.api.types.is_numeric_dtype(
            frame[value]
        ) or pd.api.types.is_bool_dtype(frame[value]):
            msg = f"value column {value!r} is not numeric"
            raise UnprocessableError(msg)
        keys = list(dict.fromkeys(keys))
        groups = frame.groupby(keys, sort=False, dropna=False)[value]
        combined = (
            groups.sum(min_count=1)
            if query.aggregate == "sum"
            else groups.agg(query.aggregate)
        )
        grouped = combined.reset_index().rename(columns={value: VALUE})
        if query.scale is not None:
            grouped[VALUE] *= query.scale
        require_within_row_limit(len(grouped))
        if query.series is not None:
            count = grouped[query.series].nunique()
            if count > MAX_SERIES:
                msg = (
                    f"{count} series on {query.series!r} exceed the {MAX_SERIES} a "
                    f"chart draws; filter {query.series} to fewer values"
                )
                raise UnprocessableError(msg)
        enc = Encoding(
            x=query.x,
            series=query.series,
            time=_is_time(grouped[query.x]),
            facet=facet,
        )
        if facet is not None:
            enc.facet_axes = definition.facet_axes or _facet_axes(grouped, facet)
        return ChartPayload(
            data=table_data(grouped, enc),
            unit=query.unit,
            title=query.title or value,
            notes=notes,
        )

    def title(self, definition: TableChart) -> str:
        """Return the generic subject and form title."""
        return default_title(definition)

    def lint(self, definition: TableChart, payload: ChartPayload) -> ChartLint:
        """Return what the payload draws, counted as its kind."""
        return table_lint(payload, definition.facet, named=definition.form != "heatmap")

    def check(self, definition: TableChart) -> None:
        """Refuse a facet that is no dimension to split by."""
        check_facet_column(definition.facet)


SOURCE = TableSource()
