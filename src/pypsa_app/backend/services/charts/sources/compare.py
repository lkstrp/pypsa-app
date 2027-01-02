"""The `compare` source: one metric across two to twelve members, as a table."""

from __future__ import annotations

import dataclasses
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Final

import pandas as pd

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import (
    MAX_SERIES,
    ChartLint,
    ChartPayload,
    CompareChart,
    Encoding,
)
from pypsa_app.backend.schemas.compare_rules import compare_refusals
from pypsa_app.backend.services.charts.bound import Bound
from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.services.charts.encoding import (
    OTHER,
    VALUE,
    check_facet_column,
    fold_series,
    table_data,
    unlimited_notes,
)
from pypsa_app.backend.services.charts.limits import (
    MAX_PANELS,
    require_within_row_limit,
)
from pypsa_app.backend.services.charts.lint import table_lint
from pypsa_app.backend.services.charts.sectors import SECTORS
from pypsa_app.backend.services.charts.sources.compare_measure import (
    Member,
    measure_query,
    members_of,
    ordinal,
    require_same_unit,
    zero_series,
)
from pypsa_app.backend.services.charts.sources.compare_scorecard import scorecard
from pypsa_app.backend.services.charts.titles import default_title
from recordstats import METRICS

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pypsa_app.backend.services.charts.sources.compare_measure import (
        Measured,
        Time,
    )
    from recordstats import Metric

__all__ = ["SOURCE", "CompareSource", "waterfall_crosses_zero"]

NETWORK: Final = "network"
CHANGE: Final = "change"
# the member a row is compared for, as the reference has rows of its own for each
_PAIR: Final = "_pair"
_TOTAL: Final = "_total"
PERCENT: Final = "%"
CROSSES_ZERO: Final = "the bridge would cross zero; drawn as stacked change"
CHANGE_MODES: Final = ("change", "percent_change")
_NOISE: Final = 1e-9


def waterfall_crosses_zero(start: float, steps: Sequence[float]) -> bool:
    """Whether the running total from `start` through `steps` crosses zero."""
    floor = _NOISE * max([1.0, abs(start), *(abs(step) for step in steps)])
    side = _sign(start, floor)
    total = start
    for step in steps:
        total += step
        now = _sign(total, floor)
        if now == 0:
            continue
        if side not in (0, now):
            return True
        side = now
    return False


def _sign(value: float, floor: float) -> int:
    return int(value > floor) - int(value < -floor)


class CompareSource:
    """One metric measured in every member, drawn in one of the compare forms."""

    name: Final = "compare"
    binds: Final = "records"

    def render(self, definition: CompareChart, bound: Bound) -> ChartPayload:
        """Measure the members and lay them out as the definition's form."""
        network_ids = list(bound.locals)
        records = list(bound.locals.values())
        query = definition.query
        members = members_of(records, network_ids, query.period)
        if definition.facet == "horizon" and any(m.horizon is None for m in members):
            lacking = next(m.id for m in members if m.horizon is None)
            msg = f"facet 'horizon' needs a horizon on every member; {lacking} has none"
            raise UnprocessableError(msg)
        reference = _reference(definition, network_ids)
        if definition.form == "scorecard":
            payload = scorecard(members, reference)
        elif definition.form == "lines":
            payload = _lines(definition, members)
        else:
            payload = _grouped(definition, members, reference)
        return payload.model_copy(
            update={"reference": reference, "ordinal": ordinal(members)}
        )

    def title(self, definition: CompareChart) -> str:
        """Return the title.

        That is the scorecard's "Headline indicators", the lines' curve, else generic.
        """
        if definition.form == "scorecard":
            return "Headline indicators"
        if definition.form == "lines":
            curve = (
                "by month" if definition.query.curve == "monthly" else "duration curve"
            )
            return default_title(definition, suffix=curve)
        return default_title(definition)

    def lint(self, definition: CompareChart, payload: ChartPayload) -> ChartLint:
        """Return the table's counts, with the members, reference and refused forms."""
        refused = ", ".join(
            f"{form} ({why})" for form, why in compare_refusals(definition).items()
        )
        note = (
            f"compare: {len(definition.networks)} members, reference "
            f"{payload.reference}; forms this query cannot take: {refused or 'none'}"
        )
        return table_lint(payload, definition.facet, [note])

    def check(self, definition: CompareChart) -> None:
        """Refuse a facet that is no dimension to split by."""
        check_facet_column(definition.facet)


def _reference(definition: CompareChart, network_ids: Sequence[str]) -> str:
    asked = definition.query.reference
    return PurePosixPath(asked).as_posix() if asked is not None else network_ids[0]


def _unit(members: Sequence[Member], measured: Sequence[Measured]) -> str | None:
    """Return the one unit the members that were measured state.

    422 when they differ.
    """
    units = {m.id: x.unit for m, x in zip(members, measured, strict=True) if x.ran}
    require_same_unit(units, {m.id: m.record for m in members})
    return next(iter(units.values()), None)


def _notes(members: Sequence[Member], measured: Sequence[Measured]) -> list[str]:
    """Return the members' own notes, the unlimited carriers, then the engine's."""
    own = (n for x in measured for n in x.notes)
    engine = (n for x in measured for n in x.engine_notes)
    unlimited = unlimited_notes(
        {m.id: x.unlimited_carriers for m, x in zip(members, measured, strict=True)}
    )
    return list(dict.fromkeys([*own, *unlimited, *engine]))


def _without_unlimited(
    measured: Sequence[Measured], pair: Sequence[Measured]
) -> list[Measured]:
    """Return `measured` without the carriers unlimited in either member of `pair`.

    Their finite value in the other member would otherwise read as a change from 0.
    What the pair still has is then compared in full, so a member without rows is
    0 there. A pair left with nothing keeps its `unlimited` rows and gets no zero.
    """
    keys = ["carrier", "bus_carrier"]
    left_out = pd.concat([x.unlimited for x in pair], ignore_index=True)
    pairs = pd.MultiIndex.from_frame(left_out[keys])
    if pairs.empty:
        return list(measured)

    def limited(rows: pd.DataFrame) -> pd.DataFrame:
        if rows.empty:
            return rows
        kept = ~pd.MultiIndex.from_frame(rows[keys]).isin(pairs)
        return rows[kept].reset_index(drop=True)

    comparable = any(not limited(x.rows).empty for x in pair)

    def unlimited(x: Measured) -> pd.DataFrame:
        if comparable:
            return x.unlimited.iloc[:0]
        return left_out if len(limited(x.rows)) < len(x.rows) else x.unlimited

    return [
        dataclasses.replace(
            x,
            rows=limited(x.rows),
            zero_rows=limited(x.zero_rows),
            unlimited=unlimited(x),
        )
        for x in measured
    ]


# Stacked, delta and dots.


def _grouped(
    definition: CompareChart, members: Sequence[Member], reference: str
) -> ChartPayload:
    query = definition.query
    measured = [measure_query(m, query) for m in members]
    unit = _unit(members, measured)
    group = None if query.by == "none" else query.by
    facet = definition.facet
    changes = definition.form == "delta" or query.relative in CHANGE_MODES
    if not changes and "carrier" not in (group, facet):
        measured = [x.with_limited_assets() for x in measured]
    notes = _notes(members, measured)
    if changes:
        frame = _pairs(members, measured, group, facet, query.metric, reference)
    else:
        frame = _long(members, measured, group, facet, query.metric)
    fold = definition.fold
    too_many = group is not None and frame[group].nunique() > MAX_SERIES
    if (
        fold is None
        and definition.form != "dots"
        and too_many
        and (frame[VALUE] == 0).all()
    ):
        # zeros rank no group above another, so a long list is no reason to refuse
        fold = MAX_SERIES - 1
    if fold is not None and group is not None:
        frame, folded = fold_series(
            frame,
            group,
            fold,
            rank_within=[_PAIR, NETWORK] if changes else [NETWORK],
            drop_rest=definition.form == "dots" or not METRICS[query.metric].additive,
        )
        notes.extend([folded] if folded else [])
    form = definition.form
    ids = [m.id for m in members]
    if form == "stacked":
        frame, unit = _stacked(frame, query.relative, unit, notes)
    elif changes:
        frame = _changes(frame, group, facet, reference, query.relative)
        if (
            form == "delta"
            and len(ids) == 2  # noqa: PLR2004
            and facet is None
            and query.relative != "percent_change"
        ):
            _bridge(frame, notes)
        unit = PERCENT if query.relative == "percent_change" else unit
    frame = _ordered(frame, definition, ids, group, facet, reference)
    _require_drawable(frame, group, facet, form)
    enc = Encoding(
        x=(group if form == "dots" else NETWORK),
        series=(NETWORK if form == "dots" else group),
        facet=facet,
    )
    used = {
        str(v)
        for col in (group, facet)
        if col == "carrier"
        for v in frame[col].unique()
        if v != OTHER
    }
    return ChartPayload(
        data=table_data(frame, enc),
        unit=unit,
        notes=notes,
        carriers=carrier_styles([m.record for m in members], used),
    )


def _pairs(
    members: Sequence[Member],
    measured: Sequence[Measured],
    group: str | None,
    facet: str | None,
    metric: Metric,
    reference: str,
) -> pd.DataFrame:
    """Return the rows of `_long` for the reference and each other member, by pair."""
    by_id = dict(zip((m.id for m in members), measured, strict=True))
    parts = []
    for member, x in by_id.items():
        if member == reference:
            continue
        limited = _without_unlimited(measured, [by_id[reference], x])
        frame = _long(members, limited, group, facet, metric)
        kept = frame[frame[NETWORK].isin([reference, member])]
        parts.append(kept.assign(**{_PAIR: member}))
    return pd.concat(parts, ignore_index=True)


def _long(
    members: Sequence[Member],
    measured: Sequence[Measured],
    group: str | None,
    facet: str | None,
    metric: Metric,
) -> pd.DataFrame:
    """One row per member, group and facet, summed or averaged."""
    keys = [NETWORK, *(c for c in (group, facet) if c is not None)]
    data = _labelled(members, [x.rows for x in measured], facet)
    if data.empty:
        frame = pd.DataFrame({c: [] for c in [*keys, VALUE]})
    else:
        grouped = data.groupby(keys, sort=False, as_index=False)[VALUE]
        additive = METRICS[metric].additive
        frame = grouped.sum(min_count=1) if additive else grouped.mean()
    if not METRICS[metric].additive:
        return frame
    return _with_zero_members(frame, members, measured, facet, metric)


def _labelled(
    members: Sequence[Member], rows: Sequence[pd.DataFrame], facet: str | None
) -> pd.DataFrame:
    """Every member's rows in one frame, with its id and the horizon a facet needs."""
    parts = []
    for member, own in zip(members, rows, strict=True):
        part = own.assign(**{NETWORK: member.id})
        if facet == "horizon":
            part = part.assign(horizon=str(member.horizon))
        parts.append(part)
    return pd.concat(parts, ignore_index=True)


def _measured_zero(member: Member, x: Measured, metric: Metric) -> bool:
    """Whether `member` measured no rows because its value is zero.

    An unsolved member did only for a metric that needs no results.
    """
    measurable = member.profile.solved or not METRICS[metric].requires_results
    return x.ran and x.rows.empty and measurable


def _with_zero_members(
    frame: pd.DataFrame,
    members: Sequence[Member],
    measured: Sequence[Measured],
    facet: str | None,
    metric: Metric,
) -> pd.DataFrame:
    """Add a zero in every group for each member that measured no rows.

    The groups are those the other members draw. When every member is zero they
    are the groups of the members' own zero rows. A group that holds one of the
    member's unlimited carriers gets no zero, as its value is not 0.
    """
    zero = [
        (m, x)
        for m, x in zip(members, measured, strict=True)
        if _measured_zero(m, x, metric)
    ]
    if not zero:
        return frame
    groups = [c for c in frame.columns if c not in (NETWORK, VALUE)]
    template = frame
    if frame.empty and groups:
        own = _labelled([m for m, _ in zero], [x.zero_rows for _, x in zero], facet)
        if own.empty:
            return frame
        template = own
    cells = template[groups].drop_duplicates() if groups else pd.DataFrame(index=[0])
    parts = [] if frame.empty else [frame]
    for member, x in zero:
        zeros = _limited_cells(cells, x).assign(**{NETWORK: member.id, VALUE: 0.0})
        if facet == "horizon":
            zeros = zeros.assign(horizon=str(member.horizon))
        parts.append(zeros[frame.columns].drop_duplicates())
    return pd.concat(parts, ignore_index=True)


def _limited_cells(cells: pd.DataFrame, x: Measured) -> pd.DataFrame:
    """Return the groups in `cells` that hold none of `x`'s unlimited carriers."""
    if x.unlimited.empty:
        return cells
    on = [c for c in cells.columns if c in x.unlimited.columns]
    if not on:
        return cells.iloc[:0]
    left_out = pd.MultiIndex.from_frame(x.unlimited[on])
    return cells[~pd.MultiIndex.from_frame(cells[on]).isin(left_out)]


def _stacked(
    frame: pd.DataFrame, relative: str, unit: str | None, notes: list[str]
) -> tuple[pd.DataFrame, str | None]:
    if relative != "share":
        return frame, unit
    negative = frame[VALUE] < 0
    if negative.any():
        notes.append(f"{int(negative.sum())} negative rows dropped from the shares")
    kept = frame[~negative].copy()
    total = kept.groupby(NETWORK)[VALUE].transform("sum")
    kept = kept[total > 0]
    kept[VALUE] = kept[VALUE] / total[total > 0] * 100
    return kept.reset_index(drop=True), PERCENT


def _changes(
    frame: pd.DataFrame,
    group: str | None,
    facet: str | None,
    reference: str,
    relative: str,
) -> pd.DataFrame:
    """Each other member's rows with `change` against the reference's in its pair."""
    rest = [c for c in (group, facet) if c is not None]
    marker = "_all"
    framed = frame if rest else frame.assign(**{marker: ""})
    index = rest or [marker]
    out = []
    for member, pair in framed.groupby(_PAIR, sort=False):
        mine = pair[pair[NETWORK] == member].set_index(index)[VALUE]
        if mine.empty:
            continue
        base = pair[pair[NETWORK] == reference].set_index(index)[VALUE]
        keys = mine.index.union(base.index, sort=False)
        change = mine.reindex(keys, fill_value=0.0) - base.reindex(keys, fill_value=0.0)
        part = pd.DataFrame(
            {
                VALUE: mine.reindex(keys, fill_value=0.0),
                CHANGE: change,
                _TOTAL: float(base.sum()),
            }
        ).reset_index()
        part.insert(0, NETWORK, member)
        out.append(part)
    if not out:
        return pd.DataFrame({c: [] for c in [NETWORK, *rest, VALUE, CHANGE]})
    data = pd.concat(out, ignore_index=True)
    noise = _NOISE * max(1.0, float(data[VALUE].abs().max()))
    data[CHANGE] = data[CHANGE].mask(data[CHANGE].abs() < noise, 0.0)
    if relative == "percent_change":
        total = data[_TOTAL].abs()
        data[CHANGE] = data[CHANGE] / total.where(total != 0) * 100
    if not rest:
        data = data.drop(columns=marker)
    return data[[NETWORK, *rest, VALUE, CHANGE]]


def _bridge(changes: pd.DataFrame, notes: list[str]) -> None:
    """Note a two-member bridge whose running total would cross zero."""
    if changes.empty:
        return
    start = float(changes[VALUE].sum() - changes[CHANGE].sum())
    steps = list(_largest_first(changes[CHANGE].dropna()))
    if waterfall_crosses_zero(start, steps):
        notes.append(CROSSES_ZERO)


def _largest_first(changes: pd.Series) -> pd.Series:
    """Sort by magnitude, an increase before a decrease of the same tier."""
    keys = pd.DataFrame({"tier": _tiers(changes.abs()), "falls": changes <= 0})
    return changes.loc[keys.sort_values(["tier", "falls"], kind="stable").index]


def _tiers(sizes: pd.Series) -> pd.Series:
    """Return each size's rank, one for all a rounding error apart, largest first."""
    ordered = sizes.sort_values(ascending=False, kind="stable")
    smaller = ordered.diff() < -_NOISE * max(1.0, ordered.max())
    return smaller.cumsum().reindex(sizes.index)


def _group_rank(
    frame: pd.DataFrame, group: str | None, key: str, *, by_sector: bool
) -> dict[str, int]:
    """Group in `SECTORS` order for sectors, else by peak value, `Other` last.

    Peaks of one tier go by label.
    """
    if group is None or frame.empty:
        return {}
    names = list(dict.fromkeys(frame[group]))
    if by_sector:
        sectors = {name: i for i, name in enumerate(SECTORS)}
        names.sort(key=lambda n: sectors.get(str(n), len(sectors)))
    else:
        peaks = frame.groupby([group, NETWORK])[key].sum().abs()
        tier = _tiers(peaks.groupby(level=group).max())
        names.sort(key=lambda n: (int(tier[n]), str(n)))
    names.sort(key=lambda n: n == OTHER)
    return {str(n): i for i, n in enumerate(names)}


def _ordered(
    frame: pd.DataFrame,
    definition: CompareChart,
    ids: Sequence[str],
    group: str | None,
    facet: str | None,
    reference: str,
) -> pd.DataFrame:
    """Rows in member order, then group order."""
    if frame.empty:
        return frame
    query = definition.query
    form = definition.form
    key = CHANGE if CHANGE in frame.columns else VALUE
    if form == "dots" and group is not None:
        rank = _dots_rank(frame, group, reference, query.relative, ids)
    else:
        rank = _group_rank(frame, group, key, by_sector=query.by == "sector")
    member_at = {m: i for i, m in enumerate(ids)}
    frame = frame.assign(
        _m=frame[NETWORK].map(member_at),
        _g=frame[group].map(lambda n: rank[str(n)]) if group else 0,
        _f=frame[facet].map({v: i for i, v in enumerate(dict.fromkeys(frame[facet]))})
        if facet
        else 0,
    )
    by = ["_f", "_g", "_m"] if form == "dots" else ["_m", "_f", "_g"]
    frame = frame.sort_values(by, kind="stable")
    if (
        form == "delta"
        and len(ids) == 2  # noqa: PLR2004 the two-member bridge
        and facet is None
        and query.relative != "percent_change"
    ):
        frame = frame.loc[_largest_first(frame[CHANGE]).index]
    return frame.drop(columns=["_m", "_g", "_f"]).reset_index(drop=True)


def _dots_rank(
    frame: pd.DataFrame,
    group: str,
    reference: str,
    relative: str,
    ids: Sequence[str],
) -> dict[str, int]:
    """Group by the reference's value, or the first drawn member's change."""
    names = list(dict.fromkeys(frame[group]))
    if relative in CHANGE_MODES:
        first = next(m for m in ids if m != reference)
        sort_on = frame[frame[NETWORK] == first].set_index(group)[CHANGE]
    else:
        sort_on = frame[frame[NETWORK] == reference].set_index(group)[VALUE]
    names.sort(key=lambda n: -float(sort_on.get(n, 0.0)))
    names.sort(key=lambda n: n == OTHER)
    return {str(n): i for i, n in enumerate(names)}


def _require_drawable(
    frame: pd.DataFrame, group: str | None, facet: str | None, form: str
) -> None:
    require_within_row_limit(len(frame))
    if group is not None and form != "dots" and frame[group].nunique() > MAX_SERIES:
        msg = (
            f"{frame[group].nunique()} series on {group!r} exceed the "
            f"{MAX_SERIES} a chart draws; set fold or filter to fewer values"
        )
        raise UnprocessableError(msg)
    if facet is not None and frame[facet].nunique() > MAX_PANELS:
        msg = (
            f"{frame[facet].nunique()} panels by {facet!r} exceed the "
            f"{MAX_PANELS} a chart draws; filter to fewer values"
        )
        raise UnprocessableError(msg)


# The lines form.


def _lines(definition: CompareChart, members: Sequence[Member]) -> ChartPayload:
    query = definition.query
    monthly = query.curve == "monthly"
    time: Time = "month" if monthly else "snapshot"
    measured = [measure_query(m, query, time) for m in members]
    unit = _unit(members, measured)
    additive = METRICS[query.metric].additive
    parts = []
    for member, x in zip(members, measured, strict=True):
        rows = x.rows
        unlimited = not x.unlimited.empty
        if additive and not unlimited and _measured_zero(member, x, query.metric):
            rows = zero_series(member, query.window, time)
        if rows.empty:
            continue
        grouped = rows.groupby(time, sort=False, as_index=False)[VALUE]
        series = grouped.sum(min_count=1) if additive else grouped.mean()
        parts.append(series.assign(**{NETWORK: member.id}))
    columns = [NETWORK, time, VALUE]
    if parts:
        frame = pd.concat(parts, ignore_index=True)[columns]
    else:
        frame = pd.DataFrame({c: [] for c in columns})
    require_within_row_limit(len(frame))
    enc = Encoding(x=time, series=NETWORK, time=not monthly)
    return ChartPayload(
        data=table_data(frame, enc), unit=unit, notes=_notes(members, measured)
    )


SOURCE = CompareSource()
