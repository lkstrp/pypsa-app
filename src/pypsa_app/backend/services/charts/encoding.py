"""Which frame column goes where.

This is the one rule behind every generic chart, and the frame as the table
payload.
"""

from __future__ import annotations

import math
import numbers
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import MAX_SERIES, Encoding, TableData
from pypsa_app.backend.services.charts.limits import MAX_PANELS, require_drawable
from recordstats import METRICS

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from recordstats import StatisticsFrame, StatisticsQuery

__all__ = [
    "MAX_SERIES",
    "OTHER",
    "TIME_COLUMNS",
    "VALUE",
    "assign_encoding",
    "cell",
    "check_facet_column",
    "empty_statistic",
    "fold_series",
    "split_unlimited",
    "table_data",
    "unlimited_note",
    "unlimited_notes",
    "unlimited_subject",
    "without_zero_series",
    "zero_noise",
]

OTHER = "Other"

TIME_COLUMNS = ("snapshot", "step")
_STRUCTURAL = ("network", "period", "scenario")
VALUE = "value"
_NOISE_RELATIVE = 1e-9


def empty_statistic(query: StatisticsQuery) -> str:
    """Say why an empty result is refused and what the query can still change."""
    if query.drop_zero:
        return (
            "the statistic is empty for this query; "
            "widen filters or set drop_zero=false"
        )
    return "the statistic has no values for this query; widen the filters"


def check_facet_column(facet: str | None) -> None:
    """Refuse a facet that is the measured number or a time column."""
    if facet == VALUE:
        msg = f"facet {facet!r} is the measured number, not a dimension to split by"
        raise UnprocessableError(msg)
    if facet in TIME_COLUMNS:
        msg = f"facet {facet!r} is a time column; chart time on x instead"
        raise UnprocessableError(msg)


def assign_encoding(
    frame: StatisticsFrame,
    query: StatisticsQuery,
    *,
    facet: str | None = None,
    fold: int | None = None,
) -> tuple[pd.DataFrame, Encoding, list[str]]:
    """Return the frame to draw, its encoding and the dropped-column notes.

    There is a `<column>: <value>` note per dropped column.

    Single-valued categorical and structural columns are dropped, then x is the
    time column or the first candidate and the series the next. A `facet`
    column is set aside first, so the rule applies per panel; it must be a
    dimension of the frame and hold at most `MAX_PANELS` values.
    """
    data = frame.frame
    if data.empty:
        raise UnprocessableError(empty_statistic(query))
    data = collapse_component(data, query)

    columns = [c for c in data.columns if c != VALUE]
    if facet is not None and facet not in columns:
        hint = (
            f"select more {facet}s to facet by it"
            if facet in _STRUCTURAL
            else f"add {facet} to groupby to facet by it"
        )
        msg = (
            f"facet {facet!r} is not a dimension of this statistic, its "
            f"dimensions: {', '.join(columns)}; {hint}"
        )
        raise UnprocessableError(msg)
    if facet is not None:
        require_drawable(data[facet].nunique(), "panels", facet, MAX_PANELS)
    columns = [c for c in columns if c != facet]
    time = [c for c in columns if c in TIME_COLUMNS]
    structural = [c for c in columns if c in _STRUCTURAL]
    categorical = [c for c in columns if c not in TIME_COLUMNS and c not in _STRUCTURAL]
    candidates = categorical + structural

    dropped = [c for c in candidates if (data[c] == data[c].iloc[0]).all()]
    notes = [f"{c}: {data[c].iloc[0]}" for c in dropped]
    candidates = [c for c in candidates if c not in dropped]
    if dropped and not time and not candidates:
        candidates = [dropped.pop()]
        notes.pop()
    data = data.drop(columns=dropped)

    x = time[0] if time else None
    if x is None and candidates:
        x = candidates.pop(0)
    series = candidates.pop(0) if candidates else None
    if candidates:
        msg = (
            f"the statistic has dimensions {', '.join(candidates)} beyond the two "
            "a chart draws; drop them from groupby or filter each down to one value "
            "(a dimension left with one value no longer counts)"
            + ("" if facet else "; or facet by one of them")
        )
        raise UnprocessableError(msg)
    if fold is not None:
        data = _fold_chosen(data, query, fold, series or x, notes, facet)
    if series is not None:
        count = len(data[series].unique())
        if count > MAX_SERIES:
            msg = (
                f"{count} series on {series!r} exceed the {MAX_SERIES} a chart "
                f"draws; filter {series} to fewer values"
            )
            raise UnprocessableError(msg)
    enc = Encoding(x=x, series=series, time=x in TIME_COLUMNS, facet=facet)
    return data, enc, notes


def fold_series(
    frame: pd.DataFrame,
    column: str,
    keep: int,
    *,
    rank_within: Sequence[str] | None = None,
    share_within: str | None = None,
    drop_rest: bool = False,
) -> tuple[pd.DataFrame, str | None]:
    """`frame` with all but the top `keep` values of `column` summed into `Other`.

    Values rank by the sum of their magnitudes over the whole frame, so a
    store that charges as much as it discharges still counts, and every facet
    panel keeps the same set. With `rank_within` they rank by their largest
    absolute value inside any one group of those columns instead, so a value
    that is large in one member only is kept. With `share_within` they rank by
    the largest share they take of any one group's magnitude, so a panel of
    small flows keeps its own main series beside a panel of large ones. With
    `drop_rest` the rest are dropped, not summed. `Other` is drawn last. A
    no-op when `column` has `keep` values or fewer.
    """
    magnitude = frame[VALUE].abs()
    if rank_within is not None:
        per_group = frame.groupby([column, *rank_within], observed=True)[VALUE].sum()
        totals = per_group.abs().groupby(level=column, observed=True).max()
    elif share_within is not None:
        per_group = magnitude.groupby(
            [frame[share_within], frame[column]], observed=True
        ).sum()
        whole = per_group.groupby(level=0, observed=True).transform("sum")
        share = (per_group / whole.where(whole > 0)).fillna(0.0)
        totals = share.groupby(level=1, observed=True).max()
    else:
        totals = magnitude.groupby(frame[column], observed=True).sum()
    if len(totals) <= keep:
        return frame, None
    ranked = totals.sort_values(ascending=False, kind="stable")
    kept = set(ranked.index[:keep])
    is_kept = frame[column].isin(kept)
    count = len(totals) - keep
    kept_rows = frame[is_kept]
    if isinstance(kept_rows[column].dtype, pd.CategoricalDtype):
        kept_rows = kept_rows.assign(**{column: kept_rows[column].astype(object)})
    if drop_rest:
        note = f"dropped {count} {column} values beyond the top {keep}"
        return kept_rows.reset_index(drop=True), note
    rest = frame[~is_kept].copy()
    rest[column] = OTHER
    keys = [c for c in frame.columns if c != VALUE]
    other = rest.groupby(keys, sort=False, as_index=False, observed=True, dropna=False)[
        VALUE
    ].sum(min_count=1)
    out = pd.concat([kept_rows, other], ignore_index=True)[list(frame.columns)]
    return out, f"folded {count} {column} values into Other"


def _fold_chosen(
    data: pd.DataFrame,
    query: StatisticsQuery,
    fold: int,
    column: str | None,
    notes: list[str],
    facet: str | None = None,
) -> pd.DataFrame:
    """Fold `column` (the series, else a categorical x), noting how many.

    With a `facet`, fold by the largest share a value takes of any one panel.
    """
    if not METRICS[query.metric].additive:
        msg = (
            f"{query.metric} cannot be folded: its values do not add up; "
            "drop fold, or filter to fewer values"
        )
        raise UnprocessableError(msg)
    if column is None or column in TIME_COLUMNS:
        return data
    data, note = fold_series(data, column, fold, share_within=facet)
    if note:
        notes.append(note)
    return data


def collapse_component(
    data: pd.DataFrame,
    query: StatisticsQuery,
    *,
    strict: bool = True,
) -> pd.DataFrame:
    """Return `data` summed over its `component` column.

    A metric that cannot be summed across components is refused, or left as it
    is when not `strict`. `groupby=False` keeps the column.
    """
    if "component" not in data.columns:
        return data
    stated = query.groupby
    if stated is False:
        return data
    keys = [c for c in data.columns if c not in ("component", VALUE)]
    if not METRICS[query.metric].additive:
        per_key = (
            data.groupby(keys, sort=False)["component"].nunique() if keys else None
        )
        many = (
            bool((per_key > 1).any())
            if per_key is not None
            else len(data["component"].unique()) > 1
        )
        if many and not strict:
            return data
        if many:
            msg = (
                f"{query.metric} cannot be summed across components; "
                "filter components down to one, or set groupby=false"
            )
            raise UnprocessableError(msg)
    if not keys:
        return pd.DataFrame({VALUE: [data[VALUE].sum(min_count=1)]})
    return data.groupby(keys, sort=False, as_index=False, observed=True)[VALUE].sum(
        min_count=1
    )


def zero_noise(frame: pd.DataFrame) -> pd.DataFrame:
    """`frame` with values at float-noise level snapped to exactly 0.

    Noise is below `_NOISE_RELATIVE` of the largest finite magnitude, or below
    that absolute amount when every value is tiny, so a constant attribute that
    sums to rounding error plots as a flat zero line. Noise differs in its last
    bits across platforms, so a payload that kept it would too. Infinite values
    stay as they are.
    """
    if frame.empty or VALUE not in frame:
        return frame
    values = pd.to_numeric(frame[VALUE], errors="coerce")
    peak = values[np.isfinite(values)].abs().max()
    if pd.isna(peak):
        return frame
    floor = max(peak * _NOISE_RELATIVE, _NOISE_RELATIVE)
    out = frame.copy()
    out[VALUE] = values.mask(values.abs() < floor, 0.0).where(values.notna())
    return out


def split_unlimited(frame: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return the rows of `frame` without an infinite value, and those with one."""
    infinite = np.isinf(pd.to_numeric(frame[VALUE], errors="coerce"))
    return (
        frame[~infinite].reset_index(drop=True),
        frame[infinite].reset_index(drop=True),
    )


def unlimited_subject(names: Sequence[str]) -> str:
    """Return the sentence start that says `names` have no limit."""
    return f"{', '.join(names)} {'has' if len(names) == 1 else 'have'} no limit"


def unlimited_note(names: Sequence[str], network: str | None = None) -> str:
    """Return the note that `names` are left out, in `network` alone if given."""
    prefix = "" if network is None else f"{network}: "
    verb = "is" if len(names) == 1 else "are"
    return f"{prefix}{unlimited_subject(names)} and {verb} left out"


def unlimited_notes(by_network: Mapping[str, Sequence[str]]) -> list[str]:
    """Return one note for the names every network leaves out, and one per network."""
    distinct = dict.fromkeys(n for names in by_network.values() for n in names)
    shared = [n for n in distinct if all(n in names for names in by_network.values())]
    notes = [unlimited_note(shared)] if shared else []
    for network, names in by_network.items():
        own = [n for n in dict.fromkeys(names) if n not in shared]
        if own:
            notes.append(unlimited_note(own, network))
    return notes


def without_zero_series(frame: pd.DataFrame) -> pd.DataFrame:
    """`frame` without missing values and without the series that are 0 throughout.

    A series is the rows that share every column but the time and the value. One
    with any nonzero value keeps its zeros, so a duration curve spans every hour.
    """
    data = frame[frame[VALUE].notna()]
    nonzero = data[VALUE] != 0
    keys = [data[c] for c in data.columns if c != VALUE and c not in TIME_COLUMNS]
    if keys:
        kept = nonzero.groupby(keys, dropna=False, observed=True).transform("any")
        data = data[kept.astype(bool)]
    elif not nonzero.any():
        data = data.iloc[:0]
    return data.reset_index(drop=True)


def table_data(frame: pd.DataFrame, enc: Encoding) -> TableData:
    """`frame` in its own row order as the table payload, with `enc`.

    Timestamps become ISO strings, missing and non-finite numbers `None`,
    anything else its string.
    """
    rows = [[cell(v) for v in raw] for raw in frame.itertuples(index=False, name=None)]
    return TableData(columns=[str(c) for c in frame.columns], rows=rows, encoding=enc)


def cell(value: object) -> str | float | None:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    if isinstance(value, pd.Timestamp):
        return str(value.isoformat())
    if pd.isna(value):
        return None
    if isinstance(value, numbers.Real) and not isinstance(value, bool):
        return float(value) if math.isfinite(value) else None
    return str(value)
