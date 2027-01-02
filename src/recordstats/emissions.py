"""The `emissions` metric: tonnes of CO2 emitted (positive) or removed (negative).

With an atmosphere bus carrier it is that bus's balance. Else it is
`Carrier.co2_emissions` times the generators' `p / efficiency`, plus the same
factor times the fall in level of stores and storage units, as in pypsa's
`primary_energy` limit. Else it is empty. An asset that must return to its first
level burns nothing. Where the level before a snapshot contradicts the asset's
energy balance, as after a rolling horizon or a partial solve, the balance
decides. App extension, so no pypsa parity case.
"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING, Literal, NamedTuple
from weakref import WeakKeyDictionary

from recordstats import operation, sums
from recordstats.aggregate import (
    bucketed_weightings,
    group_sql,
    weight_time_ports,
    window_sql,
)
from recordstats.assets import in_scenario, lit, prepare, same_key, static_scenario
from recordstats.capacity import scenario_input
from recordstats.composition import atmosphere_carrier

if TYPE_CHECKING:
    from collections.abc import Sequence

    import pandas as pd

    from recordstats.assets import Computation
    from recordstats.reader import RecordReader

__all__ = ["emissions", "emissions_notes", "emissions_unit"]

# Held by the atmosphere's own store, which the balance would count twice.
_STORED = frozenset({"Store", "StorageUnit"})

_FACTOR_NOTE = (
    "emissions: carrier emission factors \u00d7 generator primary energy, "
    "plus \u00d7 net energy drawn from stores and storage units"
)
_FACTOR = "CAST(k.co2_emissions AS DOUBLE)"


class _Level(NamedTuple):
    """The attributes that give a component's stored energy over time."""

    series: str
    initial: str
    initial_per_period: str
    cyclic: str
    cyclic_per_period: str


_LEVELS = {
    "Store": _Level(
        "e", "e_initial", "e_initial_per_period", "e_cyclic", "e_cyclic_per_period"
    ),
    "StorageUnit": _Level(
        "state_of_charge",
        "state_of_charge_initial",
        "state_of_charge_initial_per_period",
        "cyclic_state_of_charge",
        "cyclic_state_of_charge_per_period",
    ),
}

# What the energy balance reads per snapshot besides the level.
_FLOWS = {"Store": ("p",), "StorageUnit": ("p_dispatch", "p_store", "spill")}
_RATES = {
    "Store": ("standing_loss",),
    "StorageUnit": (
        "standing_loss",
        "efficiency_store",
        "efficiency_dispatch",
        "inflow",
    ),
}
# The energy a snapshot adds to the store, apart from the standing loss.
_ADDED = {
    "Store": "-p * hours",
    "StorageUnit": (
        "(p_store * efficiency_store - spill + inflow "
        "- COALESCE(p_dispatch / NULLIF(efficiency_dispatch, 0.0), 0.0)) * hours"
    ),
}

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
        return (_FACTOR_NOTE,)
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
    """Fuel burnt by generators and drawn from storage, times the carrier factor."""
    parts = [_generated(ctx), _drawn(ctx)]
    found = [part for part in parts if part is not None]
    if not found:
        return operation.grouped(ctx, [], "sum")
    union = " UNION ALL ".join(f"SELECT * FROM ({sql})" for sql, _ in found)  # noqa: S608
    return ctx.reader.query(group_sql(ctx, union, found[0][1]))


def _factor_joins(reader: RecordReader) -> str:
    """Join `k`, the carrier of the port `p`, which holds its factor."""
    carriers = reader.static_view("Carrier")
    return (
        f' JOIN "{carriers}" k ON k.name = p.carrier'
        f"{static_scenario(reader, carriers, 'k')}"
    )


def _generated(ctx: Computation) -> tuple[str, str | None] | None:
    """`p / efficiency * co2_emissions` per generator, and the time column it keeps."""
    reader = ctx.reader
    address = reader.views.series_address("Generator", "p")
    if "Generator" not in ctx.components or address is None:
        return None
    joins = _factor_joins(reader)
    mine = "p.component = 'Generator'"
    mode = ctx.query.groupby_time or "sum"

    if ctx.shared_ports and sums.answers(ctx):
        table = sums.product_sums(
            reader, "factor_energy", partial(_kept_energy, reader, address[0])
        )
        if table is not None:
            part = (table, f"s.value * {_FACTOR}", "p.pid", mine)
            return operation.from_sums(
                ctx, [part], mode, "generators", joins=joins
            ), None

    energy = _energy(
        reader, address[0], ctx.ports, window=window_sql(ctx, ctx.query.window)
    )
    values = (
        f"SELECT p.pid, t.period, t.snapshot, e.value * {_FACTOR} AS value "  # noqa: S608
        f"FROM ({energy}) e JOIN {ctx.ports} p ON p.pid = e.pid "
        f"JOIN {reader.tables.snapshots()} t ON t.sid = e.sid{joins} WHERE {mine}"
    )
    return weight_time_ports(
        ctx,
        values,
        weighting="generators",
        mode=mode,
        step=ctx.query.step,
        window=ctx.query.window,
    )


def _drawn(ctx: Computation) -> tuple[str, str | None] | None:
    """Return the fall in storage level times `co2_emissions`, as `_generated` does.

    The fall is an energy, so a `sum` leaves it unweighted, while a `mean` and a
    single snapshot divide it by the `generators` weight.
    """
    reader = ctx.reader
    components = [c for c in _LEVELS if c in ctx.components and _has_level(reader, c)]
    if not components:
        return None
    joins = _factor_joins(reader)
    mode = ctx.query.groupby_time or "sum"

    if ctx.shared_ports and sums.answers(ctx):
        table = sums.product_sums(reader, "stored_energy", partial(_kept_falls, reader))
        if table is not None:
            mine = f"({sums.restriction([(c, None) for c in components])})"
            part = (table, f"s.value * {_FACTOR}", "p.pid", mine)
            return operation.from_sums(
                ctx, [part], mode, "generators", joins=joins
            ), None

    falls = _falls(reader, components, ctx.ports)
    fall = "f.value / NULLIF(f.w, 0.0)" if mode == "none" else "f.value"
    values = (
        f"SELECT p.pid, f.period, f.snapshot, {fall} * {_FACTOR} AS value "  # noqa: S608
        f"FROM ({falls}) f JOIN {ctx.ports} p ON p.pid = f.pid{joins}"
    )
    step, window = ctx.query.step, ctx.query.window
    relation, time_col = weight_time_ports(
        ctx,
        values,
        weighting="unit",
        mode="none" if mode == "none" else "sum",
        step=step,
        window=window,
    )
    if mode != "mean":
        return relation, time_col
    weights = (
        "SELECT period, bucket, SUM(generators) AS w "  # noqa: S608
        f"FROM ({bucketed_weightings(ctx, step, window)}) GROUP BY period, bucket"
    )
    period = same_key("w.period", "r.period", varies=reader.meta.multi_period)
    bucket = "TRUE" if time_col is None else f"w.bucket = r.{time_col}"
    return (
        "SELECT r.* REPLACE (r.value / NULLIF(w.w, 0.0) AS value) "  # noqa: S608
        f"FROM ({relation}) r JOIN ({weights}) w ON {period} AND {bucket}"
    ), time_col


def _has_level(reader: RecordReader, c: str) -> bool:
    """Whether `c` has levels, which an unsolved record does not.

    A netCDF export drops a level that is 0 throughout, so optimal capacities
    count as well.
    """
    attribute = _LEVELS[c].series
    return reader.views.series_address(c, attribute) is not None and bool(
        reader.outputs & {attribute, "p_nom_opt", "e_nom_opt"}
    )


def _falls(reader: RecordReader, components: Sequence[str], ports: str) -> str:
    """Return `pid, period, snapshot, value, w`: the fall in level per snapshot.

    It covers the assets of `ports` whose carrier has a factor, over the whole
    axis, so a window may be cut from it. `w` is the `generators` weighting.
    """
    return " UNION ALL ".join(_component_falls(reader, c, ports) for c in components)


def _component_falls(reader: RecordReader, c: str, ports: str) -> str:
    level = _LEVELS[c]
    columns, specs = reader.static_columns(c), reader.attribute_specs(c)
    joins = []

    def given(attribute: str) -> str:
        default = repr(float(specs.get(attribute, {}).get("default") or 0.0))
        value, join = scenario_input(
            reader,
            attribute,
            "p.scenario",
            f"i{len(joins)}",
            static=None if attribute in columns else default,
        )
        joins.append(join)
        return f"COALESCE({value}, {default})"

    initial = given(level.initial)
    restarts = f"{given(level.initial_per_period)} <> 0"
    returns = f"{given(level.cyclic)} <> 0"
    multi = reader.meta.multi_period
    if multi:
        # Without periods pypsa ignores the flag.
        returns += f" OR {given(level.cyclic_per_period)} <> 0"
    rates = ", ".join(f"{given(rate)} AS {rate}" for rate in _RATES[c])
    static = reader.static_view(c)
    carriers = ", ".join(lit(name) for name in sorted(reader.emission_factors()))
    own = (
        f"SELECT * FROM {ports} p WHERE p.component = {lit(c)} "  # noqa: S608
        f"AND p.carrier IN ({carriers})"
    )
    assets = (
        f"SELECT p.pid, p.build_year, p.lifetime, {initial} AS initial, "  # noqa: S608
        f"{restarts} AS restarts, {rates} FROM ({own}) p "
        f'JOIN "{static}" s ON s.name = p.name{static_scenario(reader, static, "s")} '
        f"{' '.join(joins)} WHERE NOT ({returns})"
    )
    # An inactive asset's level reads 0, which is no fuel burnt.
    active = (
        "t.period >= a.build_year AND t.period < a.build_year + a.lifetime"
        if multi
        else "TRUE"
    )
    columns_sql, joins_sql = _balance_series(reader, c, own)
    rows = (
        "SELECT a.pid, a.initial, a.restarts, t.sid, t.period, t.snapshot, "  # noqa: S608
        f"t.generators AS w, t.stores AS hours, {columns_sql} "
        f"FROM ({assets}) a JOIN {reader.tables.snapshots()} t ON {active}{joins_sql}"
    )
    steps = (
        "SELECT *, COALESCE(lag(level) OVER (PARTITION BY pid, "  # noqa: S608
        "CASE WHEN restarts THEN period END ORDER BY sid), initial) AS before, "
        f"power(1.0 - standing_loss, hours) AS kept, {_ADDED[c]} AS added "
        f"FROM ({rows})"
    )
    idle = " AND ".join(f"{name} = 0" for name in ("level", *_FLOWS[c]))
    # pypsa leaves snapshots outside the solve at 0, and a rolling horizon
    # overwrites the initial level with that of its last window. The level a solve
    # starts from has no standing loss, so there the fall is what was not added.
    return (
        "SELECT pid, period, snapshot, CASE "  # noqa: S608
        "WHEN abs(before * kept + added - level) "
        "<= 1e-4 + 1e-6 * greatest(abs(before), abs(level)) THEN before - level "
        f"WHEN {idle} THEN 0.0 "
        f"ELSE -added END AS value, w FROM ({steps})"
    )


def _balance_series(reader: RecordReader, c: str, own: str) -> tuple[str, str]:
    """Return the level, flows and rates per snapshot, and the joins they need.

    The joins extend the assets `a` of the ports `own` times the snapshots `t`.
    """
    columns, joins = [], []

    def join(series: str, name: str, default: str) -> None:
        alias = f"b{len(joins)}"
        columns.append(f"COALESCE({alias}.value, {default}) AS {name}")
        joins.append(
            f" LEFT JOIN ({series}) {alias} "
            f"ON {alias}.pid = a.pid AND {alias}.sid = t.sid"
        )

    for name, attribute in (
        ("level", _LEVELS[c].series),
        *((flow, flow) for flow in _FLOWS[c]),
    ):
        address = reader.views.series_address(c, attribute)
        series = sums.matched(
            reader,
            "" if address is None else address[0],
            f"({own})",
            "m.pid AS pid, t.sid AS sid, s.value AS value",
        )
        join(series, name, "0.0")
    assets = f"SELECT pid AS aid, name, scenario FROM ({own})"  # noqa: S608
    for rate in _RATES[c]:
        series = sums.asset_series(reader, reader.attribute_view(rate), assets)
        join(f"SELECT aid AS pid, sid, value FROM ({series})", rate, f"a.{rate}")  # noqa: S608
    return ", ".join(columns), "".join(joins)


def _kept_falls(reader: RecordReader) -> str:
    """Return the fall in level of every storage asset with a factor.

    Later queries share the table, so it holds every type, not one query's.
    """
    components = [c for c in _LEVELS if _has_level(reader, c)]
    falls = _falls(reader, components, reader.tables.ports())
    return f"SELECT pid, period, value FROM ({falls})"  # noqa: S608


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
