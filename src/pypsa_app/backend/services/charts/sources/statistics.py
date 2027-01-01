"""The `statistics` source: any statistics query, as a table in one of six forms."""

from __future__ import annotations

import dataclasses
import re
from typing import TYPE_CHECKING, Final

import numpy as np
import pandas as pd

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import (
    ChartLint,
    ChartPayload,
    DurationMarks,
    Encoding,
    ReferenceLine,
    StatisticsChart,
)
from pypsa_app.backend.services.charts.aggregate import named
from pypsa_app.backend.services.charts.bound import Bound
from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.services.charts.encoding import (
    OTHER,
    TIME_COLUMNS,
    VALUE,
    assign_encoding,
    check_facet_column,
    split_unlimited,
    table_data,
    unlimited_notes,
    unlimited_subject,
    without_zero_series,
    zero_noise,
)
from pypsa_app.backend.services.charts.limits import require_within_row_limit
from pypsa_app.backend.services.charts.lint import table_lint
from pypsa_app.backend.services.charts.profile import record_profile
from pypsa_app.backend.services.charts.quantity import format_quantity
from pypsa_app.backend.services.charts.sectors import OTHER as NO_SECTOR
from pypsa_app.backend.services.charts.sectors import SECTORS, sector_of
from pypsa_app.backend.services.charts.titles import default_title
from recordstats import (
    METRICS,
    STATIC_METRICS,
    StatisticsFrame,
    StatisticsParams,
    StatisticsQuery,
    compute_statistics,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


NO_TIME_AXIS = 'needs a time axis: set groupby_time="none" or a step'
TOTAL = "total"
# The facet that reads each bus carrier as its sector and sums within it.
SECTOR: Final = "sector"
# What a flow over buses of several energy units (MWh_el beside MWh_th) reads as.
ENERGY_UNIT: Final = "MWh"
MIXED_NOTE: Final = "the buses carry several energy units, read as one"
# An area over more snapshots than this blurs into noise.
MAX_AREA_POINTS: Final = 1000
# An energy unit as the buses carry it: a time-resolved flow swaps `Wh` for
# `W` and keeps the prefix and whatever follows (`_el`).
_ENERGY: Final = re.compile(r"^([kMGTP]?)Wh(.*)$")
# Time modes that leave a flow as power: raw dispatch, or its weighted mean.
_POWER_MODES: Final = frozenset({"none", "mean"})
# Emissions: the pools the small sources and removals are summed into, the
# share of the gross under which one is small, and the float-noise floor.
OTHER_SOURCES: Final = "other sources"
OTHER_REMOVALS: Final = "other removals"
EMISSIONS_POOL: Final = 0.01
_EMISSIONS_NOISE: Final = 1e-9


def query_statistics(
    params: StatisticsParams,
    records: Sequence[Path],
    network_ids: Sequence[str],
    *,
    duration: bool = False,
) -> tuple[StatisticsQuery, StatisticsFrame]:
    """Run the statistics query `params` names over `records`.

    Returns the query and its frame. Float noise is snapped to 0 and,
    under `drop_zero`, dropped with the exact zeros; carriers are named. For a
    `duration` curve `drop_zero` drops only the series that are 0 throughout, as
    every hour of the others counts, and undefined prices are left out.

    An infinite value of an additive metric is left out with a note on its
    carrier, and refused when nothing else is left.
    """
    query = StatisticsQuery(
        networks=list(network_ids), **params.model_dump(exclude_unset=True)
    )
    drop_zero_rows = query.drop_zero and not duration
    drop_zero_series = query.drop_zero and duration
    engine_query = query.model_copy(update={"drop_zero": drop_zero_rows})
    result = compute_statistics(engine_query, records)
    data, notes = result.frame, result.notes
    unlimited = data.iloc[:0]
    if METRICS[query.metric].additive:
        data, unlimited = _without_unlimited(data, engine_query, records)
    if duration and query.metric == "prices":
        data = data[np.isfinite(data[VALUE])]
    snapped = zero_noise(data)
    if drop_zero_rows:
        snapped = snapped[snapped[VALUE] != 0].reset_index(drop=True)
    elif drop_zero_series:
        snapped = without_zero_series(snapped)
    if not unlimited.empty:
        names = _unlimited_names(unlimited, network_ids)
        if not snapped[VALUE].notna().any():
            distinct = list(dict.fromkeys(n for own in names.values() for n in own))
            msg = f"{unlimited_subject(distinct)}; there is nothing else to draw"
            raise UnprocessableError(msg)
        notes = (*notes, *unlimited_notes(names))
    if "carrier" in snapped.columns:
        snapped = snapped.assign(carrier=snapped["carrier"].map(named))
    return query, dataclasses.replace(result, frame=snapped, notes=notes)


def _without_unlimited(
    data: pd.DataFrame, query: StatisticsQuery, records: Sequence[Path]
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Split the infinite rows off `data`, the engine's answer to `query`.

    One infinite asset makes its whole group infinite, so a group without the
    carrier is measured again by asset and keeps the sum of its finite ones. A
    carrier that keeps some of its assets is named as left out in part.
    """
    finite, unlimited = split_unlimited(data)
    if unlimited.empty or query.groupby is False:
        return finite, unlimited
    if "carrier" in data.columns:
        return finite, _part_named(unlimited, finite)
    groupby = list(dict.fromkeys([*(query.groupby or ()), "carrier", "name"]))
    by_asset = compute_statistics(
        query.model_copy(update={"groupby": groupby}), records
    ).frame
    rest, unlimited = split_unlimited(by_asset)
    keys = [c for c in data.columns if c != VALUE]
    sums = rest.groupby(keys, sort=False, as_index=False, observed=True, dropna=False)[
        VALUE
    ].sum(min_count=1)
    resummed = data[keys].merge(sums, on=keys, how="left")[VALUE]
    infinite = np.isinf(data[VALUE])
    kept = data.assign(**{VALUE: data[VALUE].mask(infinite, resummed)})
    kept = kept[~infinite | kept[VALUE].notna()]
    return kept.reset_index(drop=True), _part_named(unlimited, rest)


def _part_named(unlimited: pd.DataFrame, rest: pd.DataFrame) -> pd.DataFrame:
    """Return `unlimited` with "part of" before each carrier `rest` has a value of."""
    keys = [c for c in ("network", "carrier") if c in unlimited.columns]
    drawn = pd.MultiIndex.from_frame(rest.loc[rest[VALUE].fillna(0) != 0, keys])
    part = pd.MultiIndex.from_frame(unlimited[keys]).isin(drawn)
    carrier = unlimited["carrier"].map(named).astype(object)
    return unlimited.assign(carrier=carrier.mask(part, "part of " + carrier))


def _unlimited_names(
    unlimited: pd.DataFrame, network_ids: Sequence[str]
) -> dict[str, list[str]]:
    """Return the carriers of the infinite rows by network, or their assets."""
    column = "carrier" if "carrier" in unlimited.columns else "name"
    labels = unlimited[column].map(named)
    if "network" not in unlimited.columns:
        return {network_ids[0]: list(labels.unique())}
    return {
        network: list(labels[unlimited["network"] == network].unique())
        for network in network_ids
    }


def compute_encoded(
    params: StatisticsParams,
    records: Sequence[Path],
    network_ids: Sequence[str],
    *,
    require_time: bool = False,
    facet: str | None = None,
    fold: int | None = None,
    duration: bool = False,
) -> tuple[StatisticsFrame, pd.DataFrame, Encoding, list[str]]:
    """Run the statistics query `params` names and encode its frame.

    `require_time` refuses a frame with no time column before encoding. `facet`
    names the column to split into panels. `fold` folds the smallest
    series into `Other`. `duration` reads the rows as `query_statistics` does
    for a duration curve.
    """
    query, result = query_statistics(params, records, network_ids, duration=duration)
    drop_zero_series = query.drop_zero and duration
    if facet == SECTOR:
        result = by_sector(
            result,
            query.metric,
            drop_zero=query.drop_zero and not duration,
            filtered=query.filters.bus_carrier is not None,
        )
        if drop_zero_series:
            result = dataclasses.replace(
                result, frame=without_zero_series(result.frame)
            )
    rows = result.frame
    # the zeros a duration curve keeps may be folded away before anything is drawn
    counted = rows[rows[VALUE] != 0] if drop_zero_series else rows
    require_within_row_limit(len(counted))
    if require_time and not set(TIME_COLUMNS) & set(result.frame.columns):
        raise UnprocessableError(NO_TIME_AXIS)
    frame, enc, notes = assign_encoding(result, query, facet=facet, fold=fold)
    require_within_row_limit(len(frame))
    return result, frame, enc, notes


def by_sector(
    result: StatisticsFrame,
    metric: str,
    *,
    drop_zero: bool = True,
    filtered: bool = True,
) -> StatisticsFrame:
    """Return `result` with its `bus_carrier` column read as each bus carrier's sector.

    The values are summed within a sector, sectors in `SECTORS` order.

    What a sector passes between its own bus carriers (a distribution grid, a
    store's charge and discharge) nets to its losses, dropped at 0 under
    `drop_zero`. Filtered bus carriers of several energy units read as MWh,
    with a note. A bus carrier no rule places is `Other`.
    """
    data = result.frame
    if "bus_carrier" not in data.columns:
        msg = (
            f"facet {SECTOR!r} reads the sector off bus_carrier; "
            "add bus_carrier to groupby to facet by it"
        )
        raise UnprocessableError(msg)
    if not METRICS[metric].additive:
        msg = f"{metric} cannot be summed within a sector: its values do not add up"
        raise UnprocessableError(msg)
    names = data["bus_carrier"].astype(str)
    sectors = names.map(lambda name: sector_of(name) or NO_SECTOR)
    data = data.assign(**{SECTOR: sectors}).drop(columns=["bus_carrier"])
    rank = {name: i for i, name in enumerate((*SECTORS, NO_SECTOR))}
    data = data.iloc[data[SECTOR].map(rank).argsort(kind="stable")]
    keys = [c for c in data.columns if c != VALUE]
    data = data.groupby(keys, sort=False, as_index=False, observed=True)[VALUE].sum(
        min_count=1
    )
    if drop_zero:
        data = data[data[VALUE] != 0]
    data = data.reset_index(drop=True)
    unit, notes = result.unit, result.notes
    # unfiltered, recordstats names no unit whether or not the units mix
    if unit is None and filtered:
        unit, notes = ENERGY_UNIT, (*notes, MIXED_NOTE)
    dimensions = tuple(SECTOR if d == "bus_carrier" else d for d in result.dimensions)
    return StatisticsFrame(frame=data, unit=unit, dimensions=dimensions, notes=notes)


def power_unit(unit: str | None, params: StatisticsParams, enc: Encoding) -> str | None:
    """Return `unit` as a time-resolved flow carries it.

    The buses' energy unit names what a snapshot's dispatch adds up to over a
    step (`groupby_time` "sum", the flows' default), while "none" keeps the
    dispatch as it is and "mean" averages it: both are power. Any other unit,
    or no time axis, passes through.
    """
    if unit is None or not enc.time or params.groupby_time not in _POWER_MODES:
        return unit
    match = _ENERGY.match(unit.strip())
    if match is None:
        return unit
    prefix, rest = match.groups()
    return f"{prefix}W{rest}"


def check_area_points(form: str, frame: pd.DataFrame, enc: Encoding) -> None:
    """Refuse an area over more snapshots than a chart can show as bands."""
    if form != "area" or not enc.time or enc.x is None:
        return
    points = int(frame[enc.x].nunique())
    if points > MAX_AREA_POINTS:
        msg = (
            f"an area over {points:,} snapshots blurs into noise (at most "
            f'{MAX_AREA_POINTS:,}); average it with groupby_time "mean" and a '
            'step of "D" or "W", or cut a window of a week or two'
        )
        raise UnprocessableError(msg)


def _pool(
    side: list[tuple[str, float]], floor: float, other: str, word: str, unit: str | None
) -> tuple[list[tuple[str, float]], str | None]:
    """Return `side` with its members under `floor` pooled as `other`.

    The pool is left out when even it stays under the floor. A note on what was pooled
    comes with it.
    """
    kept = [(c, v) for c, v in side if abs(v) >= floor]
    small = [(c, v) for c, v in side if abs(v) < floor]
    if not small:
        return kept, None
    pooled = sum(v for _, v in small)
    share = f"{EMISSIONS_POOL:.0%}"
    amount = format_quantity(abs(pooled), unit)
    if abs(pooled) >= floor:
        note = (
            f"{len(small)} {word} under {share} of the gross pooled as "
            f"{other} ({amount})"
        )
        return [*kept, (other, pooled)], note
    note = f"{len(small)} {word} under {share} of the gross left out ({amount})"
    return kept, note


def arrange_emissions(
    values: dict[str, float], unit: str | None
) -> tuple[list[tuple[str, float]], list[str]]:
    """Return one panel's emissions as bars, and the notes.

    Sources come largest first, then removals largest first, the small ones of each
    side pooled; the notes have the net first. Float noise is dropped.
    """
    total = sum(abs(v) for v in values.values())
    live = {c: v for c, v in values.items() if abs(v) >= _EMISSIONS_NOISE * total}
    sources = sorted(((c, v) for c, v in live.items() if v > 0), key=lambda cv: -cv[1])
    removals = sorted(((c, v) for c, v in live.items() if v < 0), key=lambda cv: cv[1])
    if not sources and not removals:
        return [], []
    gross = sum(v for _, v in sources)
    removed = -sum(v for _, v in removals)
    floor = EMISSIONS_POOL * (gross or removed)
    kept_sources, source_note = _pool(sources, floor, OTHER_SOURCES, "sources", unit)
    kept_removals, removal_note = _pool(
        removals, floor, OTHER_REMOVALS, "removals", unit
    )
    head = (
        f"net {format_quantity(gross - removed, unit)}: "
        f"{format_quantity(gross, unit)} emitted, "
        f"{format_quantity(removed, unit)} removed"
        if removals
        else f"{format_quantity(gross, unit)} emitted in total"
    )
    notes = [head, *(n for n in (source_note, removal_note) if n)]
    return [*kept_sources, *kept_removals], notes


def _emissions_bars(
    frame: pd.DataFrame, enc: Encoding, unit: str | None
) -> tuple[pd.DataFrame, list[str]]:
    """Return emissions by carrier as sources, then removals, per panel.

    `enc.x_order` is set to sources by size, then removals, each side's pool last.
    """
    x, facet = enc.x, enc.facet
    assert x is not None  # noqa: S101 the caller checked
    panels = (
        [(None, frame)]
        if facet is None
        else [(str(k), part) for k, part in frame.groupby(facet, sort=False)]
    )
    rows: list[dict[str, object]] = []
    notes: list[str] = []
    for key, part in panels:
        values: dict[str, float] = {}
        for carrier, value in zip(part[x], part[VALUE], strict=True):
            if value == value:  # noqa: PLR0124 not NaN
                values[str(carrier)] = values.get(str(carrier), 0.0) + float(value)
        bars, panel_notes = arrange_emissions(values, unit)
        prefix = "" if key is None else f"{key}: "
        notes.extend(prefix + n for n in panel_notes)
        rows.extend(
            {**({facet: key} if facet else {}), x: c, VALUE: v} for c, v in bars
        )
    if not rows:
        msg = "nothing was emitted or removed"
        raise UnprocessableError(msg)
    out = pd.DataFrame(rows, columns=[c for c in (facet, x, VALUE) if c])
    totals = out.groupby(x, sort=False)[VALUE].sum()
    pools = (OTHER_SOURCES, OTHER_REMOVALS)
    named = totals[~totals.index.isin(pools)]
    up = named[named > 0].sort_values(ascending=False, kind="stable").index
    down = named[named <= 0].sort_values(kind="stable").index
    pooled_up = [OTHER_SOURCES] if OTHER_SOURCES in totals.index else []
    pooled_down = [OTHER_REMOVALS] if OTHER_REMOVALS in totals.index else []
    enc.x_order = [*map(str, up), *pooled_up, *map(str, down), *pooled_down]
    return out, notes


def _require_sortable_series(frame: pd.DataFrame, enc: Encoding) -> None:
    """Refuse a duration curve series with no value at all, by name.

    A duration curve sorts each series by value.
    """
    groups = (
        [(TOTAL, frame)]
        if enc.series is None
        else [(str(k), part) for k, part in frame.groupby(enc.series, sort=False)]
    )
    for name, part in groups:
        if not part[VALUE].notna().any():
            msg = f"series {name!r} has no values to sort"
            raise UnprocessableError(msg)


def _mark_lines(marks: DurationMarks) -> list[ReferenceLine]:
    """Return the reference lines a marks knob draws: the mean, then each threshold."""
    return [
        *([ReferenceLine(value="mean")] if marks.mean else []),
        *(ReferenceLine(value=t, share="above") for t in marks.above),
        *(ReferenceLine(value=t, share="below") for t in marks.below),
    ]


class StatisticsSource:
    """Statistics query, encoded by `assign_encoding`, returned as a table."""

    name: Final = "statistics"
    binds: Final = "records"

    def render(self, definition: StatisticsChart, bound: Bound) -> ChartPayload:
        """Compute the statistic, encode its frame and return it as the table."""
        network_ids = list(bound.locals)
        records = list(bound.locals.values())
        params, form, facet = definition.query, definition.form, definition.facet
        fold = definition.fold
        needs_time = StatisticsChart.FORMS[form].needs_time
        if needs_time and params.metric in STATIC_METRICS:
            msg = (
                f"{params.metric} has no time axis; "
                "chart a time-resolved metric instead"
            )
            raise UnprocessableError(msg)
        result, frame, enc, notes = compute_encoded(
            params,
            records,
            network_ids,
            require_time=needs_time,
            facet=facet,
            fold=fold,
            duration=form == "duration_curve",
        )
        if form == "duration_curve":
            _require_sortable_series(frame, enc)
        check_area_points(form, frame, enc)
        if facet == SECTOR:
            enc.facet_axes = "own"
        unit = power_unit(result.unit, params, enc)
        if (
            params.metric == "emissions"
            and enc.x == "carrier"
            and enc.series is None
            and not enc.time
        ):
            frame, arranged = _emissions_bars(frame, enc, unit)
            notes = [*notes, *arranged]
            limit = record_profile(records[0]).co2_limit if len(records) == 1 else None
            if limit is not None:
                notes.append(f"the network caps CO2 at {format_quantity(limit, unit)}")
        if definition.marks is not None:
            enc.reference_lines = _mark_lines(definition.marks)
        used = {
            str(v)
            for dim in (enc.x, enc.series, enc.facet)
            if dim == "carrier"
            for v in frame[dim].unique()
            if fold is None or v != OTHER
        }
        return ChartPayload(
            data=table_data(frame, enc),
            unit=unit,
            notes=[*notes, *(n for n in result.notes if n not in notes)],
            carriers=carrier_styles(records, used),
        )

    def title(self, definition: StatisticsChart) -> str:
        """Return the generic subject and form title."""
        return default_title(definition)

    def lint(self, definition: StatisticsChart, payload: ChartPayload) -> ChartLint:
        """Return what the payload draws, counted as its kind."""
        return table_lint(payload, definition.facet, named=definition.form != "heatmap")

    def check(self, definition: StatisticsChart) -> None:
        """Refuse a facet that is no dimension to split by."""
        check_facet_column(definition.facet)


SOURCE = StatisticsSource()
