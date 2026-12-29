"""The `table` source: a CSV or NetCDF input file as a cartesian table."""

from __future__ import annotations

import math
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
    NAME_CHARS,
    apply_filters,
    local_path,
    need,
    open_dataset,
    read_frame,
    reduce_dim,
    shown_names,
)
from pypsa_app.backend.services.charts.limits import (
    MAX_PANELS,
    require_drawable,
    require_within_row_limit,
)
from pypsa_app.backend.services.charts.lint import table_lint
from pypsa_app.backend.services.charts.titles import default_title
from pypsa_app.backend.utils.text import cut

if TYPE_CHECKING:
    from pathlib import Path

    import xarray as xr

    from pypsa_app.backend.schemas.chart_inputs import (
        Filters,
        Reduction,
        TableQuery,
    )

# Panels whose largest values are further apart than this get their own axes.
OWN_AXES_ABOVE: Final = 4.0


def _netcdf_frame(
    path: Path, shown: str, query: TableQuery, keep: set[str]
) -> tuple[pd.DataFrame, list[str]]:
    with open_dataset(path, shown) as ds:
        variable = _variable(ds, query.variable)
        da: xr.DataArray = ds[variable]
        dims = [str(d) for d in da.dims]
        # Checked before reducing, as a key outside the dims reduces da to a scalar.
        unknown = sorted(keep - {*dims, variable})
        if unknown:
            msg = (
                f"unknown dimension {unknown[0]!r} of {cut(variable, NAME_CHARS)}. "
                f"Dimensions: {shown_names(dims)}"
            )
            raise UnprocessableError(msg)
        _check_reduce(query.reduce, dims, keep)
        notes: list[str] = []
        for dim in [d for d in dims if d not in keep]:
            how = query.reduce.get(dim)
            if how is None:
                notes.append(f"{dim}: first of {da.sizes[dim]}")
                how = "first"
            da = reduce_dim(da, dim, how)
        da = da.load()
    return _long_frame(da, variable), notes


def _variable(ds: xr.Dataset, variable: str | None) -> str:
    names = [str(v) for v in ds.data_vars]
    if variable is None:
        if len(names) != 1:
            msg = f"set `variable`. Variables: {shown_names(names)}"
            raise UnprocessableError(msg)
        return names[0]
    if variable not in names:
        msg = f"unknown variable {variable!r}. Variables: {shown_names(names)}"
        raise UnprocessableError(msg)
    return variable


def _check_reduce(
    reduce: dict[str, Reduction], dims: list[str], keep: set[str]
) -> None:
    for dim in reduce:
        if dim not in dims or dim in keep:
            msg = (
                f"unknown dimension {dim!r} to reduce. "
                f"Dimensions: {shown_names([d for d in dims if d not in keep])}"
            )
            raise UnprocessableError(msg)


def _long_frame(da: xr.DataArray, variable: str) -> pd.DataFrame:
    if not da.ndim:
        return pd.DataFrame({variable: da.to_numpy().reshape(1)})
    frame = da.to_series().reset_index()
    return frame.rename(columns={da.name or variable: variable})


def netcdf_rows(
    path: Path,
    shown: str,
    variable: str | None,
    reduce: dict[str, Reduction],
    filters: Filters,
) -> pd.DataFrame:
    """Return a variable as one row per cell of the dimensions not reduced.

    Filters on those dimensions and the row limit apply before the variable is read,
    as a mean or sum reads every cell left.
    """
    with open_dataset(path, shown) as ds:
        variable = _variable(ds, variable)
        da: xr.DataArray = ds[variable]
        _check_reduce(reduce, [str(d) for d in da.dims], set())
        dims = [str(d) for d in da.dims if str(d) not in reduce]
        unknown = sorted(set(filters) - {*dims, variable})
        if unknown:
            msg = (
                f"unknown column {unknown[0]!r}. "
                f"Columns: {shown_names([*dims, variable])}"
            )
            raise UnprocessableError(msg)
        for dim in [d for d in dims if d in filters]:
            labels = pd.DataFrame({dim: da[dim].to_numpy()})
            kept = apply_filters(labels, {dim: filters[dim]})
            # Without a coordinate, the kept positions would be numbered anew from 0.
            da = da.assign_coords({dim: da[dim]}).isel({dim: kept.index.to_numpy()})
        require_within_row_limit(math.prod(da.sizes[d] for d in dims))
        for dim, how in reduce.items():
            da = reduce_dim(da, dim, how)
        da = da.load()
    rest = {k: v for k, v in filters.items() if k not in dims}
    return apply_filters(_long_frame(da, variable), rest)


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
            f"{shown_names(numeric) or 'none'}. Columns: {shown_names(frame.columns)}"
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


def _check_cardinality(
    grouped: pd.DataFrame, series: str | None, facet: str | None
) -> None:
    if series is not None:
        require_drawable(grouped[series].nunique(), "series", series, MAX_SERIES)
    if facet is not None:
        # An empty cell draws its own panel.
        panels = grouped[facet].nunique(dropna=False)
        require_drawable(panels, "panels", facet, MAX_PANELS)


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
        _check_cardinality(grouped, query.series, facet)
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
