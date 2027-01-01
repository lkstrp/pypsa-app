"""The scorecard of a comparison: eight fixed indicators down, the members across."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

import pandas as pd

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import ChartPayload, Encoding
from pypsa_app.backend.services.charts.currency import letter_currency
from pypsa_app.backend.services.charts.encoding import (
    VALUE,
    table_data,
    unlimited_notes,
)
from pypsa_app.backend.services.charts.quantity import scale_for
from pypsa_app.backend.services.charts.sectors import sector_of
from pypsa_app.backend.services.charts.sources.compare_measure import (
    Measured,
    Member,
    measure,
    require_same_unit,
)
from recordstats import open_record

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

__all__ = ["INDICATORS", "inflow_carriers", "renewable_carriers", "scorecard"]

NONE_LEFT: Final = "no indicator measures two or more members"
_DISPATCH: Final = ("Generator", "Link")
_STORAGE: Final = ("Store", "StorageUnit")

# (id, label, better), `better` being the good side or `none`.
INDICATORS: Final[tuple[tuple[str, str, str], ...]] = (
    ("system_cost", "System cost", "lower"),
    ("net_co2", "Net CO₂", "lower"),
    ("electricity_price", "Mean electricity price", "lower"),
    ("renewable_share", "Renewable share of electricity", "higher"),
    ("new_generation_capacity", "New generation capacity", "none"),
    ("storage_energy_capacity", "Storage energy capacity", "none"),
    ("hydrogen_production", "Hydrogen production", "none"),
    ("curtailment", "Curtailment", "lower"),
)


def renewable_carriers(record: Path, emission_factors: dict[str, float]) -> set[str]:
    """Return generator carriers with no emission factor.

    They also have a time-varying `p_max_pu`.
    """
    with open_record(record) as reader:
        generators = reader.static("Generator", ["carrier"])
        names = reader.varying_members("Generator", "p_max_pu")
    return {
        str(carrier)
        for name, carrier in zip(generators["name"], generators["carrier"], strict=True)
        if str(name) in names and str(carrier) not in emission_factors
    }


def inflow_carriers(record: Path) -> set[str]:
    """Return storage unit carriers with a member that has natural inflow."""
    with open_record(record) as reader:
        units = reader.static("StorageUnit", ["carrier"])
        names = reader.positive_members("StorageUnit", "inflow")
    return {
        str(carrier)
        for name, carrier in zip(units["name"], units["carrier"], strict=True)
        if str(name) in names
    }


class _Reading:
    """One member's indicator: a number and its unit, or None when unmeasured.

    `unlimited` are the carriers left out of the number for having no limit.
    """

    def __init__(
        self,
        value: float | None,
        unit: str | None = None,
        unlimited: Sequence[str] = (),
    ) -> None:
        self.value = value
        self.unit = unit
        self.unlimited = unlimited


def _total(measured: Measured, *, empty: float | None = None) -> _Reading:
    """Return the sum of the rows, `empty` without any.

    A member with nothing but unlimited carriers has no value, not `empty`.
    """
    unlimited = measured.unlimited_carriers
    if not measured.rows.empty:
        value = float(measured.rows[VALUE].sum())
    else:
        value = None if unlimited else empty
    return _Reading(value, measured.unit, unlimited)


def _electricity(member: Member) -> str | None:
    return member.profile.electricity


def _price(member: Member) -> _Reading:
    bus = _electricity(member)
    if bus is None:
        return _Reading(None)
    measured = measure(member, "prices", bus_carrier=bus)
    return _total(measured)


def _produced(member: Member, bus_carrier: str | list[str]) -> Measured:
    """Supply on `bus_carrier` without the transport carriers.

    A carrier that also withdraws at the same bus carrier (a DC link between AC
    buses, an H2 pipeline) only moves energy through, so it is no production.
    Storage built as one bidirectional link on a single carrier (AC bus to
    battery bus) is dropped the same way.
    """
    kept = [c for c in _DISPATCH if c in member.profile.components]
    measured = measure(member, "supply", bus_carrier=bus_carrier, components=kept)
    supply = measured.rows
    withdrawn = measure(
        member, "withdrawal", bus_carrier=bus_carrier, components=kept
    ).rows
    transport = set(zip(withdrawn["carrier"], withdrawn["bus_carrier"], strict=True))
    through = pd.Series(
        [
            key in transport
            for key in zip(supply["carrier"], supply["bus_carrier"], strict=True)
        ],
        index=supply.index,
        dtype=bool,
    )
    measured.rows = supply[~through].reset_index(drop=True)
    return measured


def _renewable_share(member: Member) -> _Reading:
    """Storage units count with their net output when their carrier has inflow.

    Electricity they only store and return was already counted.
    """
    if "Generator" not in member.profile.components:
        return _Reading(None)
    bus = _electricity(member)
    if bus is None:
        return _Reading(None)
    rows = _produced(member, bus).rows
    factors = member.profile.emission_factors
    green = renewable_carriers(member.record, factors)
    total = rows[VALUE].sum()
    renewable = rows.loc[rows["carrier"].isin(green), VALUE].sum()
    if "StorageUnit" in member.profile.components:
        fed = inflow_carriers(member.record)
        stored = measure(
            member, "energy_balance", bus_carrier=bus, components=["StorageUnit"]
        ).rows
        # a carrier that draws more than it returns produced nothing
        stored = stored[stored["carrier"].isin(fed) & (stored[VALUE] > 0)]
        total += stored[VALUE].sum()
        renewable += stored.loc[~stored["carrier"].isin(factors), VALUE].sum()
    if total <= 0:
        return _Reading(None)
    return _Reading(float(renewable / total * 100), "%")


def _new_capacity(member: Member) -> _Reading:
    if "Generator" not in member.profile.components:
        return _Reading(None)
    measured = measure(member, "expanded_capacity", components=["Generator"])
    return _total(measured, empty=0.0)


def _storage(member: Member) -> _Reading:
    held = [c for c in _STORAGE if c in member.profile.components]
    if not held:
        return _Reading(None)
    measured = measure(member, "optimal_capacity", storage=True, components=held)
    measured.rows = measured.rows[measured.rows["sector"] != "Carbon"]
    unlimited = measured.unlimited
    measured.unlimited = unlimited[unlimited["sector"] != "Carbon"]
    return _total(measured.with_limited_assets(), empty=0.0)


def _hydrogen(member: Member) -> _Reading:
    buses = [
        b.name for b in member.profile.bus_carriers if sector_of(b.name) == "Hydrogen"
    ]
    if not buses:
        return _Reading(None)
    return _total(_produced(member, buses), empty=0.0)


def _curtailment(member: Member) -> _Reading:
    if "Generator" not in member.profile.components:
        return _Reading(None)
    measured = measure(member, "curtailment", components=["Generator"])
    return _total(measured, empty=0.0)


_READERS: Final[dict[str, Callable[[Member], _Reading]]] = {
    "system_cost": lambda m: _total(measure(m, "system_cost")),
    "net_co2": lambda m: _total(measure(m, "emissions"), empty=0.0),
    "electricity_price": _price,
    "renewable_share": _renewable_share,
    "new_generation_capacity": _new_capacity,
    "storage_energy_capacity": _storage,
    "hydrogen_production": _hydrogen,
    "curtailment": _curtailment,
}


def scorecard(members: Sequence[Member], reference: str) -> ChartPayload:
    """Return the indicators as a tidy table.

    `change` is in percent against `reference`.
    """
    records = {m.id: m.record for m in members}
    rows: list[dict[str, object]] = []
    notes: list[str] = []
    for key, label, better in INDICATORS:
        readings = {m.id: _READERS[key](m) for m in members}
        measured = {k: r for k, r in readings.items() if r.value is not None}
        unlimited = unlimited_notes(
            {
                k: r.unlimited
                for k, r in readings.items()
                if k in measured or r.unlimited
            }
        )
        notes.extend(f"{label}: {note}" for note in unlimited)
        if len(measured) < 2:  # noqa: PLR2004 a comparison needs two members
            notes.append(f"{label} dropped: measured on fewer than two members")
            continue
        require_same_unit({k: r.unit for k, r in measured.items()}, records)
        rows.extend(_rows(label, better, measured, reference, records))
    if not rows:
        raise UnprocessableError(NONE_LEFT)
    frame = pd.DataFrame(
        rows, columns=["indicator", "network", VALUE, "unit", "change", "better"]
    )
    enc = Encoding(x="network", series="indicator")
    return ChartPayload(data=table_data(frame, enc), unit=None, notes=notes)


def _rows(
    label: str,
    better: str,
    measured: dict[str, _Reading],
    reference: str,
    records: dict[str, Path],
) -> list[dict[str, object]]:
    values = {k: float(r.value) for k, r in measured.items() if r.value is not None}
    unit = letter_currency(
        next(iter(measured.values())).unit, [records[k] for k in values]
    )
    divisor, shown = scale_for(max(abs(v) for v in values.values()), unit)
    base = values.get(reference)
    # totals that leave out different carriers do not compare
    left_out = {k: set(r.unlimited) for k, r in measured.items()}
    out: list[dict[str, object]] = []
    for member, value in values.items():
        change = (
            None
            if member == reference
            or base is None
            or base == 0
            or left_out[member] != left_out[reference]
            else (value - base) / abs(base) * 100
        )
        out.append(
            {
                "indicator": label,
                "network": member,
                VALUE: value / divisor,
                "unit": shown,
                "change": change,
                "better": better,
            }
        )
    return out
