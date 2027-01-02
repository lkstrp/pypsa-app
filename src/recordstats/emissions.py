"""The `emissions` metric: tonnes of CO2 emitted (positive) or removed (negative).

With an atmosphere bus carrier it is that bus's balance, else the generators'
`p / efficiency` times `Carrier.co2_emissions`, else empty. App extension, so
no pypsa parity case.
"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING, Literal
from weakref import WeakKeyDictionary

from recordstats import operation, sums
from recordstats.aggregate import group_sql, window_sql
from recordstats.assets import in_scenario, prepare, static_scenario
from recordstats.composition import atmosphere_carrier

if TYPE_CHECKING:
    import pandas as pd

    from recordstats.assets import Computation
    from recordstats.reader import RecordReader

__all__ = ["emissions", "emissions_notes", "emissions_unit"]

# Held by the atmosphere's own store, which the balance would count twice.
_STORED = frozenset({"Store", "StorageUnit"})

Path = Literal["atmosphere", "factors", "none"]


_PATHS: WeakKeyDictionary[RecordReader, tuple[Path, str | None]] = WeakKeyDictionary()


def _path(reader: RecordReader) -> tuple[Path, str | None]:
    """Return the path this record's emissions take.

    It also returns the atmosphere carrier if any.
    """
    if reader not in _PATHS:
        _PATHS[reader] = _resolve_path(reader)
    return _PATHS[reader]


def _resolve_path(reader: RecordReader) -> tuple[Path, str | None]:
    carrier = atmosphere_carrier(reader.bus_carrier_summaries(loads=False))
    if carrier is not None:
        return "atmosphere", carrier
    if reader.emission_factors():
        return "factors", None
    return "none", None


def emissions_unit(_ctx: Computation) -> str:
    """Return the unit of every path."""
    return "t_co2"


def emissions_notes(ctx: Computation) -> tuple[str, ...]:
    """Return the note naming the path `ctx`'s record took."""
    path, carrier = _path(ctx.reader)
    if path == "atmosphere":
        return (f"emissions: CO₂ balance of bus carrier '{carrier}'",)
    if path == "factors":
        return ("emissions: carrier emission factors \u00d7 generator primary energy",)
    return ("emissions: no CO₂ bus and no emission factors",)


def emissions(ctx: Computation) -> pd.DataFrame:
    """Return the emissions of one record, by whichever path it has."""
    path, carrier = _path(ctx.reader)
    if path == "atmosphere":
        return _atmosphere_balance(ctx, str(carrier))
    if path == "factors":
        return _factor_emissions(ctx)
    return operation.grouped(ctx, [], "sum")


def _atmosphere_balance(ctx: Computation, carrier: str) -> pd.DataFrame:
    """Return the bus carrier's balance without the stores, in a context of its own."""
    filters = ctx.query.filters.model_copy(update={"bus_carrier": carrier})
    query = ctx.query.model_copy(update={"filters": filters})
    components = [c for c in ctx.components if c not in _STORED]
    own = prepare(ctx.reader, query, components, ctx.groupby)
    return operation.balance(own, "both")


def _factor_emissions(ctx: Computation) -> pd.DataFrame:
    """`p / efficiency * co2_emissions` per generator snapshot, weighted and grouped."""
    reader = ctx.reader
    address = reader.views.series_address("Generator", "p")
    if "Generator" not in ctx.components or address is None:
        return operation.grouped(ctx, [], "sum")
    carriers = reader.static_view("Carrier")
    factor_scenario = static_scenario(reader, carriers, "k")
    joins = f' JOIN "{carriers}" k ON k.name = p.carrier{factor_scenario}'
    co2 = "CAST(k.co2_emissions AS DOUBLE)"
    mine = "p.component = 'Generator'"

    if ctx.shared_ports and sums.answers(ctx):
        table = sums.product_sums(
            reader, "factor_energy", partial(_kept_energy, reader, address[0])
        )
        if table is not None:
            part = (table, f"s.value * {co2}", "p.pid", mine)
            mode = ctx.query.groupby_time or "sum"
            relation = operation.from_sums(ctx, [part], mode, "generators", joins=joins)
            return reader.query(group_sql(ctx, relation))

    energy = _energy(
        reader, address[0], ctx.ports, window=window_sql(ctx, ctx.query.window)
    )
    piece = (
        "SELECT p.component AS component, p.scenario AS scenario, "  # noqa: S608
        "t.period AS period, p.pid AS pid, p.name AS name, p.bus AS bus, "
        "p.bus_carrier AS bus_carrier, p.carrier AS carrier, "
        f"t.snapshot AS snapshot, e.value * {co2} AS value "
        f"FROM ({energy}) e JOIN {ctx.ports} p ON p.pid = e.pid "
        f"JOIN {reader.tables.snapshots()} t ON t.sid = e.sid{joins} WHERE {mine}"
    )
    return operation.grouped(ctx, [piece], "sum")


def _efficiency(reader: RecordReader, ports: str) -> tuple[str, str]:
    """Return the generators' static efficiency and their per-snapshot one.

    The first selects `pid, aid, name, static, varies`, the second `aid, sid,
    value`, empty where no generator varies.
    """
    generators = f"(SELECT * FROM {ports} WHERE component = 'Generator') p"  # noqa: S608
    spec = reader.attribute_specs("Generator").get("efficiency")
    nothing = "SELECT NULL::BIGINT AS aid, NULL::BIGINT AS sid, NULL::DOUBLE AS value"
    if spec is None:
        facts = (
            "SELECT p.pid, p.aid, p.name, 1.0 AS static, FALSE AS varies "  # noqa: S608
            f"FROM {generators}"
        )
        return facts, f"{nothing} WHERE FALSE"
    view = reader.attribute_view("efficiency")
    stochastic = reader.meta.stochastic
    facts = (
        "SELECT p.pid, p.aid, p.name, "  # noqa: S608
        f"COALESCE(e.value, {float(spec['default'])!r}) AS static, "
        f'p.name IN (SELECT name FROM "{view}" WHERE snapshot IS NOT NULL) '
        f'AS varies FROM {generators} LEFT JOIN "{view}" e '
        "ON e.name = p.name AND e.bus = p.bus AND e.snapshot IS NULL "
        f"AND {in_scenario('e.scenario', 'p.scenario', stochastic=stochastic)}"
    )
    assets = (
        "SELECT DISTINCT aid, name, scenario, bus "  # noqa: S608
        f"FROM {generators} WHERE p.name IN "
        f'(SELECT name FROM "{view}" WHERE snapshot IS NOT NULL)'
    )
    return facts, sums.asset_series(reader, view, assets, on_bus=True)


def _energy(
    reader: RecordReader,
    record_attribute: str,
    ports: str,
    *,
    window: str = "",
    varying: bool = False,
) -> str:
    """Return `pid, sid, period, value, w`: `p / efficiency` of the generators.

    `w` is the `generators` weighting, and `varying` keeps the generators whose
    efficiency has a series.
    """
    facts, series = _efficiency(reader, ports)
    keep = " WHERE varies" if varying else ""
    only = (
        f"SELECT * FROM {ports} p WHERE component = 'Generator' "  # noqa: S608
        f"AND pid IN (SELECT pid FROM ({facts}){keep})"
    )
    dispatched = sums.matched(
        reader,
        record_attribute,
        f"({only})",
        "m.pid AS pid, t.sid AS sid, t.period AS period, s.value AS value, "
        "t.generators AS w",
        window=window,
    )
    return (
        "SELECT x.pid, x.sid, x.period, "  # noqa: S608
        "x.value / NULLIF(COALESCE(et.value, f.static), 0.0) AS value, x.w "
        f"FROM ({dispatched}) x JOIN ({facts}) f ON f.pid = x.pid "
        f"LEFT JOIN ({series}) et ON et.aid = f.aid AND et.sid = x.sid"
    )


def _kept_energy(reader: RecordReader, record_attribute: str) -> str:
    """Return the weighted `p / efficiency` of every generator.

    One whose efficiency is constant divides its kept sum of `p`.
    """
    ports = reader.tables.ports()
    whole = sums.port_sums(reader, record_attribute, "generators")
    passed = _energy(reader, record_attribute, ports, varying=whole is not None)
    select = f"SELECT pid, period, value * w AS value FROM ({passed})"  # noqa: S608
    if whole is None:
        return select
    facts, _ = _efficiency(reader, ports)
    return (
        f"{select} UNION ALL SELECT s.pid, s.period, "  # noqa: S608
        f"s.net / NULLIF(f.static, 0.0) AS value FROM {whole} s "
        f"JOIN ({facts}) f ON f.pid = s.pid WHERE NOT f.varies"
    )
