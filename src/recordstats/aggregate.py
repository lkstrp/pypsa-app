"""Time and group aggregation, all in DuckDB.

A metric hands over a relation of per-port values and gets back a tidy frame,
so pandas only ever sees grouped rows.

`weight_time` joins the values to `snapshot_weightings` on `(period, snapshot)`
and reduces the snapshot axis per period. `sum` is sum(w * x), `mean` is
sum(w * x) / sum(w) with sum(w) over every snapshot of the period (a record
drops default-valued rows, so absent snapshots still weigh), `none` keeps every
snapshot unweighted.

`step` buckets the axis and reduces inside each bucket, labelled by its first
snapshot. `window` drops snapshots first. A composite metric buckets each
operand and then combines them per bucket.

`group_ports` evaluates the groupers over the port rows and sums each group. A
NULL key drops the row and a NaN value adds nothing, as in pandas.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from recordstats.assets import lit, same_key
from recordstats.errors import StatisticsQueryError
from recordstats.groupers import GROUPERS
from recordstats.time import Window, step_expr, to_naive_utc

if TYPE_CHECKING:
    from collections.abc import Callable

    import pandas as pd

    from recordstats.assets import Computation
    from recordstats.time import Step
    from recordstats.vocabulary import SnapshotWindow

__all__ = [
    "bucketed_weightings",
    "dimension_columns",
    "empty_values",
    "exact_sum",
    "fine_sum",
    "first_buckets",
    "group_ports",
    "group_sql",
    "weight_time",
    "weight_time_ports",
    "window_is_set",
    "window_sql",
]

# Columns of a values relation that identify the asset-port, in this order.
PORT_COLUMNS = (
    "component",
    "scenario",
    "period",
    "name",
    "bus",
    "bus_carrier",
    "carrier",
)

TimeMode = Literal["sum", "mean", "none"]
Weighting = Literal["objective", "generators", "stores", "unit"]

# `unit` weighs every snapshot 1, as pypsa does for start-up and shut-down costs.
_WEIGHT_SQL = {
    "objective": "objective",
    "generators": "generators",
    "stores": "stores",
    "unit": "1.0",
}

# Threads hand DuckDB's SUM its rows in no fixed order, and a float sum depends
# on the order, Kahan summation (fsum) included. Summing each group in value
# order fixes the order, so a run gives the same bits as the last one. fsum
# turns an infinite value into NaN, so groups holding one keep the plain SUM.
_CLEAN = "CASE WHEN isnan(p.value) THEN NULL ELSE p.value END"
_SAFE_SUM = (
    f"COALESCE(CASE WHEN bool_or(isinf({_CLEAN})) THEN SUM({_CLEAN}) "
    f"ELSE fsum({_CLEAN} ORDER BY {_CLEAN}) END, 0.0)"
)


# (scale in bits, magnitude the values stay under so the HUGEINT holds the sum)
_FINE = (60, 2.0**44)
_COARSE = (20, 2.0**80)


# The grids of `fine_sum`, in the same terms.
_SMALL = (92, 2.0**12)
_LARGE = (48, 2.0**56)


def _fixed_sum(value: str, bits: int, limit: float) -> str:
    """Return an aggregate adding the values under `limit` as multiples of 2^-bits."""
    scale = repr(2.0**bits)
    # Every branch of a `CASE` aggregates every row, so a value out of range is NULL.
    inside = f"CASE WHEN abs({value}) < {limit!r} THEN {value} * {scale} END"
    return f"CAST(SUM(CAST({inside} AS HUGEINT)) AS DOUBLE) / {scale}"


def fine_sum(expression: str) -> str:
    """`exact_sum` on a finer grid, for sums whose ratio is read.

    It keeps four aggregate states a group, so a sum per port and bucket stays
    cheap. A group rounds to 2^-92, one holding a magnitude of 2^12 or more to
    2^-48, and one holding 2^56 or more takes the plain `SUM`.
    """
    value = f"CAST(({expression}) AS DOUBLE)"
    largest = f"max(abs({value}))"

    # NaN compares above every number, so it takes the plain `SUM` too.
    return (
        f"CASE WHEN {largest} < {_SMALL[1]!r} THEN {_fixed_sum(value, *_SMALL)} "
        f"WHEN {largest} < {_LARGE[1]!r} THEN {_fixed_sum(value, *_LARGE)} "
        f"ELSE SUM({value}) END"
    )


def exact_sum(expression: str) -> str:
    """Return an aggregate summing `expression` to the same bits on every run.

    Each value is rounded to a multiple of 2^-60 and added as `HUGEINT`. A group
    holding a magnitude of 2^44 or more rounds to 2^-20 instead, and one holding
    2^80 or more, or a non-finite value, takes the plain `SUM`. NULL values add
    nothing, and a group without values is NULL.
    """
    value = f"CAST(({expression}) AS DOUBLE)"
    largest = f"max(abs({value}))"

    return (
        f"CASE WHEN bool_or(NOT isfinite({value})) OR {largest} >= {_COARSE[1]!r} "
        f"THEN SUM({value}) "
        f"WHEN {largest} >= {_FINE[1]!r} THEN {_fixed_sum(value, *_COARSE)} "
        f"ELSE {_fixed_sum(value, *_FINE)} END"
    )


def dimension_columns(ctx: Computation, time_col: str | None = None) -> list[str]:
    """Return the frame's dimension columns, in frame order, `value` excluded."""
    meta = ctx.reader.meta
    cols = ["component"]
    if meta.multi_period:
        cols.append("period")
    if meta.stochastic:
        cols.append("scenario")
    cols.extend(ctx.groupby if ctx.groupby is not None else ("name",))
    if time_col is not None:
        cols.append(time_col)
    return cols


def group_sql(ctx: Computation, relation: str, time_col: str | None = None) -> str:
    """Return SQL grouping and summing `relation`'s per-port values.

    `relation` carries `PORT_COLUMNS` (and `time_col` when the time axis is
    kept) plus `value`. The result's columns are `dimension_columns` then
    `value`.
    """
    keys = ctx.groupby if ctx.groupby is not None else ("name",)
    expressions = {name: GROUPERS[name].sql for name in keys}
    select = ["p.component AS component"]
    meta = ctx.reader.meta
    if meta.multi_period:
        select.append("p.period AS period")
    if meta.stochastic:
        select.append("p.scenario AS scenario")
    select.extend(f"{expr} AS {name}" for name, expr in expressions.items())
    if time_col is not None:
        select.append(f"p.{time_col} AS {time_col}")
    not_null = " AND ".join(f"({expr}) IS NOT NULL" for expr in expressions.values())
    return (
        f"SELECT {', '.join(select)}, {_SAFE_SUM} AS value "  # noqa: S608
        f"FROM ({relation}) p LEFT JOIN {ctx.buses} b ON b.name = p.bus "
        f"WHERE {not_null} GROUP BY ALL ORDER BY ALL"
    )


def group_ports(
    ctx: Computation, relation: str, time_col: str | None = None
) -> pd.DataFrame:
    """Return the grouped frame of `relation`, fetched."""
    return ctx.reader.query(group_sql(ctx, relation, time_col))


def weight_time(  # noqa: PLR0913
    ctx: Computation,
    values: str,
    *,
    weighting: Weighting,
    mode: TimeMode,
    step: Literal["M", "W", "D", "snapshot"] | None = None,
    window: SnapshotWindow | None = None,
    keys: tuple[str, ...] = PORT_COLUMNS,
    total: Callable[[str], str] = exact_sum,
) -> tuple[str, str | None]:
    """Reduce `values`' snapshot axis, and name the time column left over.

    `values` carries the `keys` (`PORT_COLUMNS` by default), `snapshot` and
    `value`. Returns the relation without `snapshot` and the time column it
    keeps: `snapshot` for `mode="none"`, `step` when bucketed, else `None`.
    """
    weights = (
        f"SELECT period, snapshot, {_WEIGHT_SQL[weighting]} AS w, bucket "  # noqa: S608
        f"FROM ({bucketed_weightings(ctx, step, window)})"
    )
    time_col: str | None
    time_expr: str | None
    if mode == "none":
        time_col = "snapshot" if step is None else "step"
        time_expr = "ws.snapshot" if step is None else "ws.bucket"
        value = "v.value"
        reduce = ""
        wsum = ""
    else:
        time_col = None if step is None else "step"
        time_expr = None if step is None else "ws.bucket"
        wsum = ", SUM(w) OVER (PARTITION BY period, bucket) AS wsum"
        weighted = total("v.value * ws.w")
        value = weighted if mode == "sum" else f"{weighted} / max(ws.wsum)"
        reduce = " GROUP BY ALL"
    port = ", ".join(f"v.{col}" for col in keys)
    select = f"{port}, " + (f"{time_expr} AS {time_col}, " if time_col else "")
    joined_period = same_key(
        "ws.period", "v.period", varies=ctx.reader.meta.multi_period
    )
    relation = (
        f"SELECT {select}{value} AS value "  # noqa: S608
        f"FROM ({values}) v JOIN (SELECT *{wsum} FROM ({weights})) ws "
        f"ON ws.snapshot = v.snapshot AND {joined_period} {reduce}"
    )
    return relation, time_col


def weight_time_ports(
    ctx: Computation,
    values: str,
    *,
    weighting: Weighting,
    mode: TimeMode,
    step: Literal["M", "W", "D", "snapshot"] | None = None,
    window: SnapshotWindow | None = None,
    total: Callable[[str], str] = exact_sum,
) -> tuple[str, str | None]:
    """`weight_time` of `values` per port, as a relation of `PORT_COLUMNS`.

    `values` carries `pid` (the port's number in `stat_ports`) and `period`
    beside `snapshot` and `value`. The reduction runs over those integers and
    the port strings are joined back once, after the rows shrink to one per port.
    """
    narrow, time_col = weight_time(
        ctx,
        f"SELECT pid, period, snapshot, value FROM ({values})",  # noqa: S608
        weighting=weighting,
        mode=mode,
        total=total,
        step=step,
        window=window,
        keys=("pid", "period"),
    )
    time = "" if time_col is None else f", r.{time_col} AS {time_col}"
    # A port held twice was summed twice above, so it joins back once.
    ports = (
        f"(SELECT DISTINCT * FROM {ctx.ports})" if ctx.repeated_ports else ctx.ports  # noqa: S608
    )
    return (
        "SELECT p.component AS component, p.scenario AS scenario, "  # noqa: S608
        "r.period AS period, p.name AS name, p.bus AS bus, "
        f"p.bus_carrier AS bus_carrier, p.carrier AS carrier{time}, r.value AS value "
        f"FROM ({narrow}) r JOIN {ports} p ON p.pid = r.pid"
    ), time_col


def empty_values(ctx: Computation) -> str:
    """Return an empty values relation, for a query with nothing to count."""
    snapshot = "TIMESTAMP" if ctx.reader.snapshot_is_timestamp else "BIGINT"
    return (
        "SELECT NULL::VARCHAR AS component, NULL::VARCHAR AS scenario, "
        "NULL::BIGINT AS period, NULL::VARCHAR AS name, NULL::VARCHAR AS bus, "
        "NULL::VARCHAR AS bus_carrier, NULL::VARCHAR AS carrier, "
        f"NULL::BIGINT AS pid, NULL::{snapshot} AS snapshot, "
        "NULL::DOUBLE AS value WHERE FALSE"
    )


def bucketed_weightings(
    ctx: Computation,
    step: Step | None,
    window: SnapshotWindow | None,
    table: str | None = None,
) -> str:
    """Return SQL of the snapshot weightings inside `window`, with each row's `bucket`.

    `table` reads them from a table with those columns instead of the record's view.

    A bucket is the first snapshot (per period) of the row's calendar step, the
    snapshot itself for `snapshot`, and the constant `0` without a step. An
    integer axis supports only `snapshot`.
    """
    base = (
        f"SELECT * FROM {table or f'"{ctx.reader.snapshot_weightings}"'}"  # noqa: S608
        f"{window_sql(ctx, window)}"
    )
    if step is None:
        bucket = "0"
    elif step == "snapshot":
        bucket = "snapshot"
    elif not ctx.reader.snapshot_is_timestamp:
        msg = f"step: {step!r} needs timestamp snapshots, this network's are positions"
        raise StatisticsQueryError(msg)
    else:
        truncated = step_expr(
            "snapshot", Window(is_datetime=True, step=step, start=None, end=None)
        )
        bucket = f"MIN(snapshot) OVER (PARTITION BY period, {truncated})"
    return f"SELECT *, {bucket} AS bucket FROM ({base})"  # noqa: S608


def window_is_set(window: SnapshotWindow | None) -> bool:
    """Whether `window` bounds the snapshots at all."""
    return window is not None and (window.start is not None or window.end is not None)


def window_sql(ctx: Computation, window: SnapshotWindow | None) -> str:
    """Return a `WHERE` clause over `snapshot`, start inclusive and end exclusive."""
    if window is None or not window_is_set(window):
        return ""
    if not ctx.reader.snapshot_is_timestamp:
        msg = "window: needs timestamp snapshots, this network's are positions"
        raise StatisticsQueryError(msg)
    bounds = []
    if window.start is not None:
        start = to_naive_utc(window.start).isoformat()
        bounds.append(f"snapshot >= CAST({lit(start)} AS TIMESTAMP)")
    if window.end is not None:
        end = to_naive_utc(window.end).isoformat()
        bounds.append(f"snapshot < CAST({lit(end)} AS TIMESTAMP)")
    return " WHERE " + " AND ".join(bounds)


def first_buckets(
    ctx: Computation,
    step: Step | None,
    window: SnapshotWindow | None,
) -> str:
    """Return SQL `(period, step)`: each period's first bucket of the windowed axis."""
    return (
        "SELECT period, MIN(bucket) AS step "  # noqa: S608
        f"FROM ({bucketed_weightings(ctx, step, window)}) GROUP BY period"
    )
