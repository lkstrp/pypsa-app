"""Measuring one member of a comparison as rows of carrier, bus carrier and sector."""

from __future__ import annotations

import dataclasses
import itertools
import math
from typing import TYPE_CHECKING, Any, Final, Literal

import pandas as pd

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.services.charts.aggregate import named
from pypsa_app.backend.services.charts.currency import letter_currency
from pypsa_app.backend.services.charts.encoding import (
    VALUE,
    split_unlimited,
    without_zero_series,
    zero_noise,
)
from pypsa_app.backend.services.charts.limits import require_within_row_limit
from pypsa_app.backend.services.charts.profile import record_profile
from pypsa_app.backend.services.charts.sectors import member_sector
from recordstats import (
    CAPACITY_METRICS,
    METRICS,
    StatisticsFilters,
    StatisticsQuery,
    compute_statistics,
    open_record,
    to_naive_utc,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from pypsa_app.backend.schemas.catalogue import RecordProfile
    from pypsa_app.backend.schemas.charts import CompareQuery
    from recordstats import Metric, SnapshotWindow

__all__ = [
    "CAPITAL",
    "OPERATIONAL",
    "Measured",
    "Member",
    "measure",
    "measure_query",
    "members_of",
    "ordinal",
    "require_same_unit",
    "zero_series",
]

CAPITAL: Final = "capital"
OPERATIONAL: Final = "operational"
SECTOR: Final = "sector"
_HORIZONS: Final = "planning_horizons"
Time = Literal["total", "snapshot", "month"]
Direction = Literal["supply", "withdrawal", "both"]


@dataclasses.dataclass(frozen=True)
class Member:
    """One compared network: its id, record, profile, measured period and horizon."""

    id: str
    record: Path
    profile: RecordProfile
    period: int | None
    horizon: int | None


@dataclasses.dataclass
class Measured:
    """One member's measure: tidy rows, the engine's unit and notes.

    `zero_rows` are the rows of a summed total that `rows` leaves out as 0.
    `unlimited` are the rows of an additive metric whose value is infinite, which
    `rows` leaves out. Their value is the sum of the assets that have a limit.
    `ran` is False when the member holds nothing to measure.
    """

    rows: pd.DataFrame
    unit: str | None = None
    notes: list[str] = dataclasses.field(default_factory=list)
    ran: bool = True
    engine_notes: list[str] = dataclasses.field(default_factory=list)
    zero_rows: pd.DataFrame = dataclasses.field(default_factory=pd.DataFrame)
    unlimited: pd.DataFrame = dataclasses.field(
        default_factory=lambda: _empty(cost_type=False, time="total")
    )

    @property
    def unlimited_carriers(self) -> list[str]:
        """The distinct carriers of `unlimited`, in row order."""
        return list(self.unlimited["carrier"].unique())

    def with_limited_assets(self) -> Measured:
        """Return the measure for a sum over carriers.

        `rows` then holds the assets with a limit of an unlimited carrier too, and
        `unlimited` names that carrier as left out in part.
        """
        part = self.unlimited[VALUE] != 0
        if not part.any():
            return self
        carrier = self.unlimited["carrier"]
        return dataclasses.replace(
            self,
            rows=pd.concat([self.rows, self.unlimited[part]], ignore_index=True),
            unlimited=self.unlimited.assign(
                carrier=carrier.mask(part, "part of " + carrier.astype(str))
            ),
        )


def members_of(
    records: Sequence[Path], network_ids: Sequence[str], period: int | None
) -> list[Member]:
    """Return the members in the order given, each at `period` or its last one."""
    members = []
    for record, network_id in zip(records, network_ids, strict=True):
        profile = record_profile(record)
        chosen = _period(profile, network_id, period)
        members.append(
            Member(
                id=network_id,
                record=record,
                profile=profile,
                period=chosen,
                horizon=_horizon(record, chosen),
            )
        )
    return members


def _period(profile: RecordProfile, network_id: str, asked: int | None) -> int | None:
    if not profile.multi_period:
        return None
    if asked is None:
        return profile.periods[-1]
    if asked not in profile.periods:
        msg = f"{network_id} has no investment period {asked}"
        raise UnprocessableError(msg)
    return asked


def _horizon(record: Path, period: int | None) -> int | None:
    """`meta["planning_horizons"]` (the last of a list), else the measured period."""
    with open_record(record) as reader:
        stated = reader.metadata().get(_HORIZONS)
    if isinstance(stated, list):
        stated = stated[-1] if stated else None
    if isinstance(stated, bool) or not isinstance(stated, int | float):
        return period
    return int(stated) if math.isfinite(stated) else period


def ordinal(members: Sequence[Member]) -> bool:
    """Return True when every horizon is set and they rise strictly in member order."""
    horizons = [m.horizon for m in members]
    if any(h is None for h in horizons):
        return False
    rising = [h for h in horizons if h is not None]
    return all(a < b for a, b in itertools.pairwise(rising))


def require_same_unit(units: dict[str, str | None], records: dict[str, Path]) -> None:
    """Return the one unit every member states, 422 naming two that differ."""
    lettered = {
        member: letter_currency(unit, [records[member]])
        for member, unit in units.items()
    }
    distinct = list(dict.fromkeys(lettered.values()))
    if len(distinct) > 1:
        first, second = distinct[:2]
        msg = (
            f"the members measure different units: {first or 'none'} and "
            f"{second or 'none'}; compare members that share a unit and currency"
        )
        raise UnprocessableError(msg)


def _bus_carriers(value: str | list[str] | None) -> list[str] | None:
    if value is None:
        return None
    return [value] if isinstance(value, str) else list(value)


def measure_query(
    member: Member, query: CompareQuery, time: Time = "total"
) -> Measured:
    """`member`'s statistic as `query` asks, split by cost type when it says so."""
    return measure(
        member,
        query.metric,
        carrier=query.carrier,
        bus_carrier=query.bus_carrier,
        components=query.components,
        sector=query.sector,
        direction=query.direction,
        storage=query.storage,
        window=query.window,
        cost_type=query.by == "cost_type",
        time=time,
    )


def measure(  # noqa: PLR0913 one engine call's knobs, all keyword-only
    member: Member,
    metric: Metric,
    *,
    carrier: str | list[str] | None = None,
    bus_carrier: str | list[str] | None = None,
    components: Sequence[str] | None = None,
    sector: Sequence[str] | None = None,
    direction: Direction | None = None,
    storage: bool = False,
    window: SnapshotWindow | None = None,
    cost_type: bool = False,
    time: Time = "total",
) -> Measured:
    """One engine call (two for a cost split) at the member's period."""
    asked = _bus_carriers(bus_carrier)
    notes: list[str] = []
    if asked is not None:
        present = {b.name for b in member.profile.bus_carriers}
        notes = [f"{member.id} has no {name}" for name in asked if name not in present]
        asked = [name for name in asked if name in present]
        if not asked:
            return Measured(
                _empty(cost_type=cost_type, time=time), notes=notes, ran=False
            )
    if storage and metric not in CAPACITY_METRICS:
        msg = f"storage works on the capacity metrics, not {metric!r}"
        raise UnprocessableError(msg)
    if METRICS[metric].requires_prices and not _has_prices(member):
        notes.append(f"{member.id} holds no prices")
        return Measured(_empty(cost_type=cost_type, time=time), notes=notes, ran=False)
    calls: list[tuple[Metric, str | None]] = (
        [("capex", CAPITAL), ("opex", OPERATIONAL)] if cost_type else [(metric, None)]
    )
    frames: list[pd.DataFrame] = []
    zero_frames: list[pd.DataFrame] = []
    unlimited_frames: list[pd.DataFrame] = []
    unit: str | None = None
    engine_notes: list[str] = []
    for engine_metric, label in calls:
        frame, zeros, infinite, unit, more = _call(
            member,
            engine_metric,
            StatisticsFilters(
                carrier=carrier,
                bus_carrier=asked,
                components=None if components is None else list(components),
            ),
            direction=direction,
            storage=storage,
            window=window,
            time=time,
        )
        engine_notes.extend(more)
        if label is not None:
            frame = frame.assign(cost_type=label)
            zeros = zeros.assign(cost_type=label)
            infinite = infinite.assign(cost_type=label)
        frames.append(frame)
        zero_frames.append(zeros)
        unlimited_frames.append(infinite)
    rows = pd.concat(frames, ignore_index=True)
    zero_rows = pd.concat(zero_frames, ignore_index=True)
    unlimited = pd.concat(unlimited_frames, ignore_index=True)
    if unit is None and metric in ("supply", "withdrawal") and asked:
        units = {b.unit for b in member.profile.bus_carriers if b.name in asked}
        unit = units.pop() if len(units) == 1 else None
    if sector is not None:
        rows = rows[rows[SECTOR].isin(sector)].reset_index(drop=True)
        zero_rows = zero_rows[zero_rows[SECTOR].isin(sector)].reset_index(drop=True)
        unlimited = unlimited[unlimited[SECTOR].isin(sector)].reset_index(drop=True)
    ran = not rows.empty or window is None or not _steps(member, window).empty
    if not ran:
        notes.append(f"{member.id} has no snapshots in the window")
    elif metric == "emissions" and rows.empty:
        notes.append(f"{member.id} books no emissions")
    return Measured(
        rows,
        unit,
        notes,
        ran=ran,
        engine_notes=list(dict.fromkeys(engine_notes)),
        zero_rows=zero_rows,
        unlimited=unlimited,
    )


def _has_prices(member: Member) -> bool:
    with open_record(member.record) as reader:
        return reader.has_prices


def _steps(member: Member, window: SnapshotWindow | None) -> pd.Series:
    """Return the snapshots of the member's period inside `window`."""
    with open_record(member.record) as reader:
        axis = reader.weightings()
    if member.period is not None:
        axis = axis[axis["period"] == member.period]
    steps = axis["snapshot"]
    if window is not None and window.start is not None:
        steps = steps[steps >= to_naive_utc(window.start)]
    if window is not None and window.end is not None:
        steps = steps[steps < to_naive_utc(window.end)]
    return steps


def zero_series(
    member: Member, window: SnapshotWindow | None, time: Time
) -> pd.DataFrame:
    """Return a zero at each `time` step of the member's period inside `window`."""
    steps = _steps(member, window)
    if time == "month":
        steps = pd.to_datetime(steps).dt.strftime("%b").drop_duplicates()
    return pd.DataFrame({time: steps, VALUE: 0.0})


def _empty(*, cost_type: bool, time: Time) -> pd.DataFrame:
    columns = ["carrier", "bus_carrier", SECTOR, VALUE]
    if cost_type:
        columns.insert(3, "cost_type")
    if time != "total":
        columns.insert(3, time)
    return pd.DataFrame({c: [] for c in columns})


def _groupby(metric: str) -> list[str] | None:
    if metric == "emissions":
        return ["carrier"]
    return ["bus_carrier"] if metric == "prices" else ["carrier", "bus_carrier"]


def _call(
    member: Member,
    metric: Metric,
    filters: StatisticsFilters,
    *,
    direction: Direction | None,
    storage: bool,
    window: SnapshotWindow | None,
    time: Time,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, str | None, list[str]]:
    """Return one member's rows, zero rows, infinite rows, unit and notes.

    The rows are over all components.
    """
    options: dict[str, Any] = {}
    if time == "snapshot":
        options["groupby_time"] = "none"
    if time == "month":
        options["step"] = "M"
    # pypsa's per-bus price series is not aggregated, so it takes no grouping
    groupby = None if metric == "prices" and time == "snapshot" else _groupby(metric)
    query = StatisticsQuery(
        metric=metric,
        networks=[member.id],
        groupby=groupby,
        filters=filters,
        window=window,
        storage=storage,
        direction=direction,
        drop_zero=False,
        **options,
    )
    result = compute_statistics(query, [member.record])
    data, unlimited = result.frame, result.frame.iloc[:0]
    if METRICS[metric].additive:
        data, unlimited = split_unlimited(data)
    if not unlimited.empty:
        unlimited = _limited_sums(unlimited, query, member.record)
    data = zero_noise(data)
    nonzero = data[VALUE].notna() & (data[VALUE] != 0)
    # the zeros a snapshot series keeps are summed away before anything is drawn
    require_within_row_limit(int(nonzero.sum()))
    # an unsolved record holds no prices and reads 0 at every bus
    measured = member.profile.solved or bool(nonzero.any())
    named_zeros = time == "total" and METRICS[metric].additive
    zeros = data[data[VALUE] == 0] if named_zeros else data.iloc[:0]
    if measured and not METRICS[metric].additive:
        # averaged below, so a bus or carrier at 0 throughout counts too
        data = data[data[VALUE].notna()].reset_index(drop=True)
    elif time == "snapshot":
        data = without_zero_series(data)
    else:
        data = data[nonzero].reset_index(drop=True)
    if member.period is not None and "period" in data.columns:
        data = data[data["period"] == member.period]
        zeros = zeros[zeros["period"] == member.period]
        unlimited = unlimited[unlimited["period"] == member.period]
    bus = filters.bus_carrier if isinstance(filters.bus_carrier, str) else None
    if bus is None and isinstance(filters.bus_carrier, list):
        bus = filters.bus_carrier[0] if len(filters.bus_carrier) == 1 else None
    return (
        _tidy(data, metric, time, bus),
        _tidy(zeros, metric, time, bus),
        _tidy(unlimited, metric, time, bus),
        result.unit,
        list(result.notes),
    )


def _limited_sums(
    unlimited: pd.DataFrame, query: StatisticsQuery, record: Path
) -> pd.DataFrame:
    """Return the infinite rows with the sum of their finite assets as value."""
    groupby = ["name", *(query.groupby or ())]
    by_asset = compute_statistics(
        query.model_copy(update={"groupby": groupby}), [record]
    ).frame
    finite, _ = split_unlimited(by_asset)
    keys = [c for c in unlimited.columns if c != VALUE]
    sums = finite.groupby(keys, as_index=False, dropna=False)[VALUE].sum()
    return unlimited[keys].merge(sums, on=keys, how="left").fillna({VALUE: 0.0})


def _tidy(data: pd.DataFrame, metric: str, time: Time, bus: str | None) -> pd.DataFrame:
    """Return the engine frame in tidy columns, a per-bus price taking carrier `bus`."""
    time_col = {"total": None, "snapshot": "snapshot", "month": "step"}[time]
    data = data.copy()
    if "bus_carrier" not in data.columns:
        data["bus_carrier"] = bus
    if "carrier" not in data.columns:
        data["carrier"] = None
    keys = ["carrier", "bus_carrier", *([time_col] if time_col else [])]
    additive = METRICS[metric].additive
    grouped = data.groupby(keys, sort=False, dropna=False, as_index=False)[VALUE]
    data = grouped.sum(min_count=1) if additive else grouped.mean()
    for column in ("carrier", "bus_carrier"):
        data[column] = data[column].map(named)
    if metric == "prices":
        data["carrier"] = data["bus_carrier"]
    data[SECTOR] = [
        member_sector(c, b)
        for c, b in zip(data["carrier"], data["bus_carrier"], strict=True)
    ]
    extra: list[str] = []
    if time == "snapshot":
        extra = ["snapshot"]
    elif time == "month":
        data["month"] = pd.to_datetime(data.pop("step")).dt.strftime("%b")
        extra = ["month"]
    return data[["carrier", "bus_carrier", SECTOR, *extra, VALUE]]
