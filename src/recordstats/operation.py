"""Energy and operation metrics.

The metrics are balance, supply, withdrawal, transmission, curtailment and
capacity factor.

Mirrors pypsa's `n.statistics` of the same names. All of them weigh a snapshot
by `generators`, Store and StorageUnit included, and read a port's dispatch from
its `p<port>` series, where an absent row is a zero.

`energy_balance` is `sign * p<port>`, clipped per asset and snapshot by
`direction` (`supply` below 0, `withdrawal` above 0 as a positive magnitude,
`both` unclipped). `supply` and `withdrawal` are the same with one direction.
`transmission` is the raw `p<port>` of the branches that join two buses of one
bus carrier (`assets.transmission_branches`), first port by default.
`curtailment` is `clip(p_max_pu * p_nom_opt - p, lower=0)` for the assets that
carry a time-varying `p_max_pu` series (pypsa also counts a static one, a
registered divergence). `capacity_factor` is `|operation|` over
`optimal_capacity` of the same query, per group, with `p0` as the operation
variable for a Line or Transformer, `e` for a Store and `p` otherwise.
"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING, Literal, cast

from recordstats import capacity, sums
from recordstats.aggregate import (
    dimension_columns,
    empty_values,
    exact_sum,
    group_sql,
    weight_time,
    weight_time_ports,
    window_is_set,
    window_sql,
)
from recordstats.assets import (
    BRANCH_COMPONENTS,
    check_bus_columns,
    component_ports,
    in_scenario,
    lit,
    same_key,
    static_scenario,
    transmission_branches,
)
from recordstats.errors import StatisticsQueryError

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    import pandas as pd

    from recordstats.aggregate import TimeMode, Weighting
    from recordstats.assets import Computation
    from recordstats.query import StatisticsQuery
    from recordstats.reader import RecordReader
    from recordstats.sums import Members

__all__ = [
    "balance",
    "capacity_factor",
    "curtailment",
    "dispatch_ports",
    "energy_balance",
    "energy_unit",
    "from_sums",
    "grouped",
    "operation_frame",
    "operation_variable",
    "supply",
    "transmission",
    "transmission_components",
    "withdrawal",
]

# A group's capacity within this share of its summed magnitudes is zero, as a
# branch's `+s` and `-s` over two ports sum to rounding noise in DuckDB.
_NOISE = 1e-12

Direction = Literal["supply", "withdrawal", "both"]

# The clip applied to the signed dispatch `x` of one asset in one snapshot.
_CLIP = {
    "supply": "GREATEST({x}, 0.0)",
    "withdrawal": "GREATEST(-({x}), 0.0)",
    "both": "{x}",
}


# The clip and sign of `_CLIP` applied to a port's kept sums `s`: a negative sign
# swaps the two halves. `+ 0.0` keeps a zero from reading -0.0.
_SIGNED_SUM = {
    "supply": "CASE WHEN p.sign < 0 THEN -p.sign * s.neg ELSE p.sign * s.pos END + 0.0",
    "withdrawal": (
        "CASE WHEN p.sign < 0 THEN -p.sign * s.pos ELSE p.sign * s.neg END + 0.0"
    ),
    "both": "p.sign * s.net + 0.0",
}

# The column of `sums.group_series` each direction reads, the clip of `_CLIP`.
_GROUP_SUM = {"supply": "pos", "withdrawal": "neg", "both": "net"}
# The groupers no two ports of a `gid` differ in.
_GROUP_KEYS = frozenset({"carrier", "bus_carrier"})


def transmission_components(query: StatisticsQuery) -> tuple[str, ...]:
    """Return the branch types asked for, any other type having no transmission."""
    requested = query.filters.components
    return tuple(
        c
        for c in (requested if requested is not None else sorted(BRANCH_COMPONENTS))
        if c in BRANCH_COMPONENTS
    )


def _time_mode(ctx: Computation, default: TimeMode) -> TimeMode:
    return ctx.query.groupby_time or default


def _reduced(
    ctx: Computation,
    values: str,
    mode: TimeMode,
    weighting: Weighting = "generators",
    total: Callable[[str], str] = exact_sum,
) -> tuple[str, str | None]:
    query = ctx.query
    return weight_time_ports(
        ctx,
        values,
        weighting=weighting,
        mode=mode,
        step=query.step,
        window=query.window,
        total=total,
    )


def grouped(
    ctx: Computation,
    pieces: list[str],
    default: TimeMode,
    weighting: Weighting = "generators",
    *,
    total: Callable[[str], str] = exact_sum,
) -> pd.DataFrame:
    """Reduce the union of per-component `pieces` over time, then group."""
    union = " UNION ALL ".join(f"SELECT * FROM ({p})" for p in pieces)  # noqa: S608
    relation, time_col = _reduced(
        ctx,
        union if pieces else empty_values(ctx),
        _time_mode(ctx, default),
        weighting,
        total,
    )
    return ctx.reader.query(group_sql(ctx, relation, time_col))


def energy_balance(ctx: Computation) -> pd.DataFrame:
    """`sign * p<port>` per asset port, clipped by the query's direction."""
    # The query refuses `input` and `output` for this metric.
    direction = cast("Direction", ctx.query.direction or "both")
    return balance(ctx, direction)


def supply(ctx: Computation) -> pd.DataFrame:
    """Return the positive part of the energy balance."""
    return balance(ctx, "supply")


def withdrawal(ctx: Computation) -> pd.DataFrame:
    """Return the negative part of the energy balance, as a positive magnitude."""
    return balance(ctx, "withdrawal")


def balance(ctx: Computation, direction: Direction) -> pd.DataFrame:
    """Return the grouped `direction` clip of `sign * p<port>`."""
    relation = _from_group_series(ctx, _GROUP_SUM[direction], _time_mode(ctx, "sum"))
    if relation is None:
        relation, _ = _grouped_series(
            ctx,
            dispatch_ports(ctx),
            "sum",
            _SIGNED_SUM[direction],
            _CLIP[direction].format(x="p.sign * s.value"),
        )
    return ctx.reader.query(relation)


def _from_group_series(ctx: Computation, column: str, mode: TimeMode) -> str | None:
    """Return the grouped SQL of the kept group series' `column`.

    `None` when the series cannot answer: the query has a window, reduces the
    whole axis, groups by more than a `gid` holds, or holds a port twice, or the
    record keeps no series.
    """
    query = ctx.query
    if (
        not (ctx.shared_ports and (query.step is not None or mode == "none"))
        or ctx.repeated_ports
        or window_is_set(query.window)
        or ctx.groupby is None
        or not _GROUP_KEYS.issuperset(ctx.groupby)
    ):
        return None
    table = sums.group_series(ctx.reader)
    if table is None:
        return None
    values = (
        f"SELECT s.gid, t.period, t.snapshot, s.{column} AS value "  # noqa: S608
        f"FROM {table} s JOIN {ctx.reader.tables.snapshots()} t ON t.sid = s.sid "
        f"WHERE s.gid IN (SELECT gid FROM {ctx.ports})"
    )
    reduced, time_col = weight_time(
        ctx,
        values,
        weighting="generators",
        mode=mode,
        step=query.step,
        keys=("gid", "period"),
    )
    labels = (
        "SELECT DISTINCT gid, component, scenario, carrier, bus_carrier "  # noqa: S608
        f"FROM {ctx.ports}"
    )
    relation = (
        "SELECT g.component, g.scenario, r.period, NULL::VARCHAR AS name, "  # noqa: S608
        "NULL::VARCHAR AS bus, g.bus_carrier, g.carrier, "
        f"{f'r.{time_col}, ' if time_col else ''}r.value "
        f"FROM ({reduced}) r JOIN ({labels}) g ON g.gid = r.gid"
    )
    return group_sql(ctx, relation, time_col)


def dispatch_ports(ctx: Computation) -> Members:
    """Return the dispatch of every port of `stat_ports`, by record attribute."""
    return sums.dispatch_members(
        ctx.reader,
        ((c, port) for c in ctx.components for port in component_ports(ctx, c)),
    )


def _scanned(
    ctx: Computation,
    members: Members,
    value: str,
    *,
    asset: bool = False,
    where: str = "TRUE",
) -> list[str]:
    """One select per record attribute, `value` of `p` and the scan's `s`."""
    if not members:
        return []
    snapshots = ctx.reader.tables.snapshots()
    # An asset's series is filed under its port 0, which every port reads.
    on = "p.aid" if asset else "p.pid"
    return [
        "SELECT p.component AS component, p.scenario AS scenario, "  # noqa: S608
        "t.period AS period, p.pid AS pid, p.bid AS bid, p.name AS name, "
        "p.bus AS bus, p.bus_carrier AS bus_carrier, p.carrier AS carrier, "
        f"t.snapshot AS snapshot, {value} AS value "
        f"FROM ({sums.scan(ctx, record, asset=asset)}) s "
        f"JOIN {ctx.ports} p ON {on} = s.pid "
        f"JOIN {snapshots} t ON t.sid = s.sid "
        f"WHERE ({sums.restriction(ports)}) AND {where}"
        for record, ports in members.items()
    ]


def _kept(ctx: Computation, members: Members) -> dict[str, str] | None:
    """Return the kept sums of `members`' attributes, `None` to scan instead."""
    if not (ctx.shared_ports and sums.answers(ctx)):
        return None
    tables = {}
    for record in members:
        table = sums.port_sums(ctx.reader, record, "generators")
        if table is None:
            return None
        tables[record] = table
    return tables


def _grouped_series(  # noqa: PLR0913
    ctx: Computation,
    members: Members,
    default: TimeMode,
    summed: str,
    per_snapshot: str,
    *,
    asset: bool = False,
    where: str = "TRUE",
    total: Callable[[str], str] = exact_sum,
) -> tuple[str, str | None]:
    """Return the grouped SQL of `members`' series and the time column it keeps.

    `summed` is the value over `p` and the kept sums `s`, `per_snapshot` the one
    over `p` and a scanned row `s`. `where` restricts `p`.
    """
    mode = _time_mode(ctx, default)
    tables = _kept(ctx, members)
    if tables is None:
        pieces = _scanned(ctx, members, per_snapshot, asset=asset, where=where)
        union = " UNION ALL ".join(f"SELECT * FROM ({p})" for p in pieces)  # noqa: S608
        relation, time_col = _reduced(
            ctx, union if pieces else empty_values(ctx), mode, total=total
        )
        return group_sql(ctx, relation, time_col), time_col

    on = "p.aid" if asset else "p.pid"
    parts = [
        (tables[record], summed, on, f"({sums.restriction(ports)}) AND {where}")
        for record, ports in members.items()
    ]
    return group_sql(ctx, from_sums(ctx, parts, mode, "generators")), None


def from_sums(
    ctx: Computation,
    parts: Sequence[tuple[str, str, str, str]],
    mode: TimeMode,
    weighting: Weighting,
    *,
    joins: str = "",
    per_period: str = "",
) -> str:
    """Return the values relation of kept sums, `PORT_COLUMNS` and `value`.

    Each part is `(table, value, on, where)`: the kept table read as `s` on the
    port number `on` of `p`, the value over `p` and `s`, and a restriction of
    `p`. `joins` follow over `p` and `s`. A `mean` divides by the period's
    `weighting` sum, and `per_period` names a factor the period weighting
    `pwt` holds, applied on a multi-period record.
    """
    varies = ctx.reader.meta.multi_period
    weights = ""
    if mode == "mean":
        # Over every snapshot of the period, whether or not the series has a row.
        column = "1.0" if weighting == "unit" else weighting
        weights = (
            f" JOIN (SELECT period, {exact_sum(column)} AS wsum "  # noqa: S608
            f"FROM {ctx.reader.tables.snapshots()} GROUP BY period) w "
            f"ON {same_key('w.period', 's.period', varies=varies)}"
        )
    factor = ""
    if per_period and varies:
        factor = f" * pwt.{per_period}"
        weights += (
            f' JOIN "{ctx.reader.period_weightings}" pwt ON pwt.period = s.period'
        )
    pieces = []
    for table, value, on, where in parts:
        reduced = f"({value}) / w.wsum" if mode == "mean" else value
        pieces.append(
            "SELECT p.component AS component, p.scenario AS scenario, "  # noqa: S608
            "s.period AS period, p.name AS name, p.bus AS bus, "
            "p.bus_carrier AS bus_carrier, p.carrier AS carrier, "
            f"{reduced}{factor} AS value "
            f"FROM {ctx.ports} p JOIN {table} s ON s.pid = {on}{weights}{joins} "
            f"WHERE {where}"
        )
    if not pieces:
        return empty_values(ctx)
    return " UNION ALL ".join(f"SELECT * FROM ({p})" for p in pieces)  # noqa: S608


def energy_unit(ctx: Computation) -> str | None:
    """Return the bus carriers' unit when the filter names carriers of one unit."""
    bus_carrier = ctx.query.filters.bus_carrier
    if bus_carrier is None:
        return None
    if isinstance(bus_carrier, str):
        exact = ctx.reader.query(
            f"SELECT DISTINCT carrier, unit FROM {ctx.buses} WHERE carrier = $p",  # noqa: S608
            {"p": bus_carrier},
        )
        buses = (
            exact
            if not exact.empty
            else ctx.reader.query(
                f"SELECT DISTINCT carrier, unit FROM {ctx.buses} "  # noqa: S608
                "WHERE regexp_matches(carrier, $p)",
                {"p": bus_carrier},
            )
        )
        wanted = set(buses["carrier"].dropna())
        absent = set() if wanted else {bus_carrier}
    else:
        buses = ctx.reader.query(f"SELECT DISTINCT carrier, unit FROM {ctx.buses}")  # noqa: S608
        wanted = set(bus_carrier)
        absent = wanted - set(buses["carrier"].dropna())
    if absent:
        # pypsa's `bus_carrier_unit` raises ValueError for these.
        msg = f"filters.bus_carrier: {sorted(absent)} not among the bus carriers"
        raise StatisticsQueryError(msg)
    units = set(buses[buses["carrier"].isin(wanted)]["unit"].dropna())
    return units.pop() if len(units) == 1 else None


def transmission(ctx: Computation) -> pd.DataFrame:
    """Raw `p<port>` of the branches that transmit between buses of one carrier."""
    bus_carrier = ctx.query.filters.bus_carrier
    wanted = (
        [None]
        if bus_carrier is None
        else [bus_carrier]
        if isinstance(bus_carrier, str)
        else bus_carrier
    )
    members_of: set[tuple[str, str]] = set()
    for carrier in wanted:
        found = transmission_branches(ctx.reader, carrier)
        members_of |= set(zip(found["component"], found["name"], strict=True))
    types = {c for c, _ in members_of}
    members: Members = {}
    for record, ports in dispatch_ports(ctx).items():
        kept = [(c, port) for c, port in ports if c in types]
        if kept:
            members[record] = kept
    named = []
    for c in sorted({c for ports in members.values() for c, _ in ports}):
        keep = ", ".join(lit(n) for n in sorted(n for t, n in members_of if t == c))
        named.append(f"(p.component = {lit(c)} AND p.name IN ({keep}))")
    if named:
        check_bus_columns(ctx.reader, ctx.groupby)
    relation, _ = _grouped_series(
        ctx,
        members,
        "sum",
        "s.net",
        "s.value",
        where=f"({' OR '.join(named) or 'FALSE'})",
    )
    return ctx.reader.query(relation)


def curtailment(ctx: Computation) -> pd.DataFrame:
    """`clip(p_max_pu * p_nom_opt - p, lower=0)` for assets with a `p_max_pu` series."""
    reader = ctx.reader
    mode = _time_mode(ctx, "sum")
    components = [c for c in ctx.components if _curtailable(reader, c)]
    if ctx.shared_ports and sums.answers(ctx) and components:
        table = sums.product_sums(
            reader, "curtailment", partial(_kept_curtailment, reader)
        )
        if table is not None:
            mine = sums.restriction([(c, None) for c in components])
            part = (table, "s.value", "p.aid", f"({mine})")
            relation = from_sums(ctx, [part], mode, "generators")
            return reader.query(group_sql(ctx, relation))

    pieces = []
    window = window_sql(ctx, ctx.query.window)
    for c in components:
        values = _curtailed(reader, c, ctx.ports, window)
        pieces.append(
            "SELECT p.component AS component, p.scenario AS scenario, "  # noqa: S608
            "t.period AS period, p.pid AS pid, p.name AS name, p.bus AS bus, "
            "p.bus_carrier AS bus_carrier, p.carrier AS carrier, "
            "t.snapshot AS snapshot, v.value AS value "
            f"FROM ({values}) v JOIN {ctx.ports} p ON p.aid = v.pid "
            f"JOIN {reader.tables.snapshots()} t ON t.sid = v.sid "
            f"WHERE p.component = {lit(c)}"
        )
    return grouped(ctx, pieces, "sum")


def _curtailable(reader: RecordReader, c: str) -> bool:
    return (
        "p_max_pu" in reader.attribute_specs(c)
        and "p_nom" in reader.static_columns(c)
        and not _p_unstored(reader, c)
    )


def _kept_curtailment(reader: RecordReader) -> str:
    """Return the weighted curtailment of every asset, filed under its `aid`."""
    ports = reader.tables.ports()
    snapshots = reader.tables.snapshots()
    found = reader.query(f"SELECT DISTINCT component FROM {ports}")  # noqa: S608
    selects = [
        "SELECT v.pid, t.period, v.value * t.generators AS value "  # noqa: S608
        f"FROM ({_curtailed(reader, c, ports, '')}) v "
        f"JOIN {snapshots} t ON t.sid = v.sid"
        for c in sorted(found["component"])
        if _curtailable(reader, c)
    ]
    return " UNION ALL ".join(selects) or (
        "SELECT NULL::BIGINT AS pid, NULL::BIGINT AS period, NULL::DOUBLE AS value "
        "WHERE FALSE"
    )


def _curtailed(reader: RecordReader, c: str, ports: str, window: str) -> str:
    """Return `pid, sid, value`: each asset of `c` with a series, every snapshot.

    `pid` is the asset's `aid` in `ports`.
    """
    specs = reader.attribute_specs(c)
    static_view = reader.static_view(c)
    static = (
        "CAST(s.p_max_pu AS DOUBLE)"
        if "p_max_pu" in reader.static_columns(c)
        else repr(float(specs["p_max_pu"]["default"]))
    )
    limit = reader.attribute_view("p_max_pu")
    nominal = reader.output_view("p_nom_opt")
    stochastic = reader.meta.stochastic
    scenario = "p.scenario"
    # Per-asset statics join before the snapshots multiply the rows.
    assets = (
        "SELECT p.aid AS aid, p.name AS name, p.scenario AS scenario, "  # noqa: S608
        f"COALESCE(st.value, {static}) AS limit_static, "
        "COALESCE(nom.value, 0.0) AS nominal "
        f"FROM (SELECT DISTINCT aid, name, scenario FROM {ports} "
        f"WHERE component = {lit(c)}) p "
        f'JOIN (SELECT DISTINCT name, scenario FROM "{limit}" '
        "WHERE snapshot IS NOT NULL) a ON a.name = p.name "
        f"AND {in_scenario('a.scenario', scenario, stochastic=stochastic)} "
        f'LEFT JOIN "{limit}" st ON st.name = p.name AND st.snapshot IS NULL '
        f"AND {in_scenario('st.scenario', scenario, stochastic=stochastic)} "
        f'LEFT JOIN "{nominal}" nom ON nom.name = p.name '
        f"AND {in_scenario('nom.scenario', scenario, stochastic=stochastic)} "
        f'LEFT JOIN "{static_view}" s ON s.name = p.name'
        f"{static_scenario(reader, static_view, 's')}"
    )
    series = sums.asset_series(
        reader,
        limit,
        f"SELECT aid, name, scenario FROM ({assets})",  # noqa: S608
    )
    dispatch = "SELECT NULL::BIGINT AS pid, NULL::BIGINT AS sid, NULL::DOUBLE AS value"
    address = reader.views.series_address(c, "p")
    if address is not None:
        own = f"(SELECT * FROM {ports} p WHERE {sums.restriction([(c, None)])})"  # noqa: S608
        dispatch = sums.matched(
            reader,
            address[0],
            own,
            "m.pid AS pid, t.sid AS sid, s.value AS value",
            window=window,
            asset=True,
        )
    else:
        dispatch += " WHERE FALSE"
    return (
        "SELECT b.aid AS pid, w.sid AS sid, "  # noqa: S608
        "GREATEST(COALESCE(ts.value, b.limit_static) * b.nominal "
        "- COALESCE(po.value, 0.0), 0.0) AS value "
        f"FROM ({assets}) b CROSS JOIN "
        f"(SELECT sid FROM {reader.tables.snapshots()}{window}) w "
        f"LEFT JOIN ({series}) ts ON ts.aid = b.aid AND ts.sid = w.sid "
        f"LEFT JOIN ({dispatch}) po ON po.pid = b.aid AND po.sid = w.sid"
    )


def _p_unstored(reader: RecordReader, c: str) -> bool:
    """Whether a branch type's `p` was never stored but its `p0` was.

    pypsa's `get_operation` then falls back to `p0`, while curtailment reads `p`
    directly, gets NaN and counts nothing.
    """
    if c not in BRANCH_COMPONENTS:
        return False
    kept = reader.views.p_unstored
    if c not in kept:
        kept[c] = not _stored(reader, c, "p") and _stored(reader, c, "p0")
    return kept[c]


def _stored(reader: RecordReader, c: str, variable: str) -> bool:
    """Whether the output `variable` has a row of a member of `c`."""
    row = reader.query(
        f'SELECT 1 FROM "{reader.output_view(variable)}" o '  # noqa: S608
        f'JOIN "{reader.static_view(c)}" s ON s.name = o.name LIMIT 1'
    )
    return not row.empty


def operation_variable(ctx: Computation, c: str) -> str:
    """PyPSA's `get_operation`: the reference dispatch attribute of `c`."""
    if c in {"Line", "Transformer"}:
        return "p0"
    if c == "Store":
        return "e"
    return "p0" if _p_unstored(ctx.reader, c) else "p"


def operation_frame(
    ctx: Computation, *, total: Callable[[str], str] = exact_sum
) -> tuple[str, str | None]:
    """Return the grouped SQL of `|operation|`, mean over time by default.

    `total` sums a scan, the kept sums have their own grid.
    """
    members: Members = {}
    for c in ctx.components:
        address = ctx.reader.views.series_address(c, operation_variable(ctx, c))
        if address is not None:
            members.setdefault(address[0], []).append((c, None))
    return _grouped_series(
        ctx, members, "mean", "s.pos + s.neg", "abs(s.value)", asset=True, total=total
    )


def capacity_factor(ctx: Computation) -> pd.DataFrame:
    """`|operation|` per group over the group's optimal capacity."""
    operation, time_col = operation_frame(ctx)
    keys = dimension_columns(ctx)
    values = capacity.capacity_values(ctx, optimal=True)
    optimal = group_sql(ctx, values)
    magnitude = group_sql(
        ctx,
        f"SELECT * REPLACE (abs(value) AS value) FROM ({values})",  # noqa: S608
    )
    on = ", ".join(keys)
    return ctx.reader.query(
        f"SELECT {', '.join(f'n.{k}' for k in dimension_columns(ctx, time_col))}, "  # noqa: S608
        "n.value / CASE WHEN isfinite(m.value) "
        f"AND abs(d.value) <= {_NOISE} * m.value THEN 0.0 ELSE d.value END AS value "
        f"FROM ({operation}) n JOIN ({optimal}) d USING ({on}) "
        f"JOIN ({magnitude}) m USING ({on}) ORDER BY ALL"
    )
