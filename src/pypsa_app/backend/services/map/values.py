"""One map source's numbers: a statistic (`s:<metric>`) or an attribute.

An attribute source is spelled `a:<Component>.<attribute>`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

import pandas as pd

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.schemas.network import MapSteps, MapTarget, SourceValuesResponse
from pypsa_app.backend.services.map.carriers import (
    resolve_carrier,
    transmission_carriers,
)
from pypsa_app.backend.services.map.catalog import (
    BRANCH_COMPONENTS,
    attribute_signed,
    statistic_listed,
    statistic_query,
)
from pypsa_app.backend.utils.serializers import clean_float
from pypsa_app.backend.workdir.record import record_version, require_version
from recordstats import (
    METRICS,
    STATIC_METRICS,
    ComponentNotFoundError,
    open_record,
    require_within_cell_budget,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime
    from pathlib import Path

    from recordstats import RecordReader, Step, StepAxis

__all__ = ["network_source_values", "parse_source"]

_SOURCE_FORM = "source must be 's:<statistic>' or 'a:<Component>.<attribute>'"


def parse_source(
    text: str,
) -> tuple[Literal["statistic"], str] | tuple[Literal["attribute"], str, str]:
    """`text` as `("statistic", metric)` or `("attribute", component, name)`.

    The first dot of an attribute reference splits component from name.
    """
    kind, _, rest = text.partition(":")
    if kind == "s" and rest:
        return "statistic", rest
    if kind == "a":
        component, dot, name = rest.partition(".")
        if dot and component and name:
            return "attribute", component, name
    raise UnprocessableError(_SOURCE_FORM)


def network_source_values(  # noqa: PLR0913
    record_path: Path,
    bus_carrier: str | None,
    target: MapTarget,
    source: str,
    *,
    step: Step | None,
    start: datetime | None,
    end: datetime | None,
    version: str | None = None,
    version_of: Callable[[Path], str] = record_version,
) -> SourceValuesResponse:
    """`source` over the members of `target`, per step when it varies in time.

    A `version` must hold both before and after the read, else
    `RecordChangedError`: a record replaced mid-read could otherwise hand back
    the new record's values under the old version. `version_of` reads the
    record's version.
    """
    parsed = parse_source(source)
    if version is not None:
        require_version(record_path, version, version_of)
    with open_record(record_path) as reader:
        reader.require_flat()
        resolved = resolve_carrier(reader, bus_carrier)
        if parsed[0] == "statistic":
            values = _statistic(
                reader, resolved, target, parsed[1], step=step, start=start, end=end
            )
        else:
            values = _attribute(
                reader, target, parsed[1], parsed[2], step=step, start=start, end=end
            )
    if version is not None:
        require_version(record_path, version, version_of)
    return values


def _statistic(
    reader: RecordReader,
    resolved: str | None,
    target: MapTarget,
    metric: str,
    *,
    step: Step | None,
    start: datetime | None,
    end: datetime | None,
) -> SourceValuesResponse:
    if metric not in METRICS or not statistic_listed(reader, metric, target):
        msg = f"statistic '{metric}' is not a map source"
        raise NotFoundError(msg)
    time_varying = metric not in STATIC_METRICS
    signed = METRICS[metric].signed
    if resolved is None:
        return SourceValuesResponse(
            unit=None,
            signed=signed,
            time_varying=time_varying,
            members=[],
            component=None,
            carrier=None,
            steps=None,
            values=[[]],
        )
    query = statistic_query(
        metric,
        target,
        resolved,
        step=reader.effective_step(step),
        start=start,
        end=end,
        is_datetime=reader.snapshot_is_timestamp,
    )
    stepped = reader.steps(step, start, end) if time_varying else None
    if stepped is not None:
        require_within_cell_budget(
            _member_count(reader, target, resolved), len(stepped.start)
        )
    answer = reader.statistics(query)
    frame = _collapse(reader, answer.frame, metric, target, resolved)
    keys = ["bus", "carrier"] if target == "bus" else ["component", "name"]
    index = frame[keys].drop_duplicates().sort_values(keys)
    rows = list(index.itertuples(index=False, name=None))
    if stepped is None:
        values = [_static_row(frame, keys, rows)]
    else:
        values = _stepped_rows(frame, keys, rows, stepped)
    first = [row[0] for row in rows]
    second = [row[1] for row in rows]
    return SourceValuesResponse(
        unit=answer.unit,
        signed=signed,
        time_varying=time_varying,
        members=first if target == "bus" else second,
        component=first if target == "branch" else None,
        carrier=second if target == "bus" else None,
        steps=(
            None
            if stepped is None
            else MapSteps(start=stepped.start, weight=stepped.weight)
        ),
        values=values,
    )


def _member_count(reader: RecordReader, target: MapTarget, resolved: str) -> int:
    """Upper bound on the members statistics returns, read before they run."""
    if target == "bus":
        return _bus_pair_count(reader, resolved)
    return _port0_branch_count(reader, resolved)


def _port0_branch_count(reader: RecordReader, resolved: str) -> int:
    """Branches whose port 0 sits at one of `resolved`'s buses.

    The branch query fetches all of them, the conversion links `_collapse` drops
    afterwards included.
    """
    buses = reader.static("Bus", ["carrier"])
    at = buses.loc[buses["carrier"] == resolved, "name"]
    count = 0
    for component in sorted(
        set(BRANCH_COMPONENTS) & reader.connected & reader.components
    ):
        ports = reader.connections(component)
        ports = ports[(ports["order_key"] == 0) & ports["bus"].isin(at)]
        count += ports["name"].nunique()
    return count


def _bus_pair_count(reader: RecordReader, resolved: str) -> int:
    """Distinct `(bus, carrier)` pairs of the ports at `resolved`'s buses.

    A member's carrier is null where its component has no carrier column.
    """
    buses = reader.static("Bus", ["carrier"])
    at = buses.loc[buses["carrier"] == resolved, "name"]
    dropped = transmission_carriers(reader, resolved)
    pairs = []
    for component in sorted(reader.connected):
        ports = reader.connections(component)[["name", "bus"]]
        ports = ports[ports["bus"].isin(at)]
        if ports.empty:
            continue
        if "carrier" in reader.static_columns(component):
            ports = ports.merge(reader.static(component, ["carrier"]), on="name")
        else:
            ports = ports.assign(carrier=None)
        pairs.append(ports[~ports["carrier"].isin(dropped)][["bus", "carrier"]])
    if not pairs:
        return 0
    return len(pd.concat(pairs).drop_duplicates())


def _collapse(
    reader: RecordReader,
    frame: pd.DataFrame,
    metric: str,
    target: MapTarget,
    resolved: str,
) -> pd.DataFrame:
    """`frame` over the drawn members only, one row per member (and step)."""
    if target == "bus":
        keys = ["bus", "carrier"]
        frame = frame[~frame["carrier"].isin(transmission_carriers(reader, resolved))]
    else:
        keys = ["component", "name"]
        drawn = reader.transmission_branches(resolved)[["component", "name"]]
        frame = frame.merge(drawn.drop_duplicates(), on=keys, how="inner")
    by = [*keys, *(["step"] if "step" in frame.columns else [])]
    agg = "sum" if METRICS[metric].additive else "mean"
    return frame.groupby(by, as_index=False)["value"].agg(agg)


def _static_row(
    frame: pd.DataFrame, keys: list[str], rows: list[tuple[str, str]]
) -> list[float | None]:
    if not rows:
        return []
    column = frame.set_index(keys)["value"]
    return [clean_float(column.get(row)) for row in rows]


def _label_key(value: object) -> object:
    return pd.Timestamp(value) if not isinstance(value, int | float) else int(value)


def _step_labels(stepped: StepAxis) -> dict[object, str]:
    """The label of each engine bucket, keyed by its first snapshot."""
    if stepped.step == "all":
        return {}
    return {
        _label_key(first): label
        for first, label in zip(stepped.first, stepped.start, strict=True)
    }


def _stepped_rows(
    frame: pd.DataFrame,
    keys: list[str],
    rows: list[tuple[str, str]],
    stepped: StepAxis,
) -> list[list[float | None]]:
    """One row per step label, one column per member, 0 where the engine has none."""
    steps = stepped.start
    if not rows:
        return [[] for _ in steps]
    if "step" in frame.columns:
        labels = _step_labels(stepped)
        frame = frame.assign(step=[labels.get(_label_key(v)) for v in frame["step"]])
        frame = frame.dropna(subset=["step"])
    else:
        frame = frame.assign(step=steps[0] if steps else None)
    require_within_cell_budget(len(rows), len(steps))
    # `pivot` keeps a NaN value, which `pivot_table` would drop to a zero.
    pivot = frame.pivot(index=keys, columns="step", values="value")  # noqa: PD010
    index = pd.MultiIndex.from_tuples(rows, names=keys)
    dense = pivot.reindex(index=index, columns=steps, fill_value=0.0)
    return [[clean_float(v) for v in column] for column in dense.to_numpy().T]


def _attribute(
    reader: RecordReader,
    target: MapTarget,
    component: str,
    name: str,
    *,
    step: Step | None,
    start: datetime | None,
    end: datetime | None,
) -> SourceValuesResponse:
    allowed = ("Bus",) if target == "bus" else BRANCH_COMPONENTS
    if component not in allowed or component not in reader.components:
        msg = f"Component '{component}' not found"
        raise ComponentNotFoundError(msg)
    resolved = reader.resolve_attribute(component, name)
    if resolved.dtype != "numeric":
        msg = f"source '{name}' is categorical and has no values to draw"
        raise UnprocessableError(msg)
    read = reader.attribute_values(component, name, step=step, start=start, end=end)
    return SourceValuesResponse(
        unit=resolved.unit,
        signed=attribute_signed(reader, component, name, resolved),
        time_varying=resolved.time_varying,
        members=read.members,
        component=[component] * len(read.members) if target == "branch" else None,
        carrier=None,
        steps=(
            None
            if read.steps is None
            else MapSteps(start=read.steps.start, weight=read.steps.weight)
        ),
        values=[[clean_float(v) for v in row] for row in read.values],  # noqa: PD011
    )
