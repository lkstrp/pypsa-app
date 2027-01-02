"""The cost metrics: capex, installed and expanded capex, overnight cost, fom, opex.

Mirrors pypsa's `n.statistics` cost expressions.

Capital cost per unit of capacity is pypsa's `periodized_cost`: where an asset
has an `overnight_cost`, `overnight_cost * annuity(discount_rate, lifetime) *
nyears`, else its `capital_cost`. `nyears` is the period's objective weight sum
over 8760 h, and a record whose periods differ in length cannot carry an
overnight cost (pypsa raises, so does the engine).

`capex` is `<nom>_opt * (cost + capital_cost_piecewise_opt)`, `installed_capex`
is `<nom> * cost` and `expanded_capex` their unclipped difference. `fom` is
`<nom>_opt * fom_cost`. `overnight_cost` is `<nom>_opt * overnight cost`, derived
from `capital_cost / (annuity * nyears)` where none is stored. `opex` sums, per
cost type present, the dispatch variable times the switchable cost (series if
the record has one, else static) plus its piecewise output, weighted by the
objective snapshot weights. Start-up and shut-down costs weigh every snapshot 1
and count committable assets only, stand-by costs weigh the commitment status.
`system_cost` is capex + fom + opex under the same filters.

On a multi-period record every value but `overnight_cost`, a one-off sum, is
multiplied by its period's objective weight, which pypsa skips for `fom` (a
registered divergence).
A static metric gets one row per period an asset is active in, as capacity does.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Literal

from recordstats import operation, sums
from recordstats.aggregate import (
    dimension_columns,
    empty_values,
    first_buckets,
    group_ports,
    group_sql,
    weight_time_ports,
    window_is_set,
    window_sql,
)
from recordstats.assets import (
    in_scenario,
    lit,
    period_expansion,
    same_key,
    scenario_scope,
)
from recordstats.capacity import (
    NOMINAL_ATTRS,
    capacity_components,
    scenario_input,
)
from recordstats.errors import StatisticsQueryError

if TYPE_CHECKING:
    from collections.abc import Sequence

    import pandas as pd

    from recordstats.aggregate import TimeMode, Weighting
    from recordstats.assets import Computation
    from recordstats.query import StatisticsQuery
    from recordstats.reader import RecordReader
    from recordstats.sums import Members
    from recordstats.vocabulary import CostType

__all__ = [
    "capex",
    "cost_unit",
    "expanded_capex",
    "fom",
    "installed_capex",
    "opex",
    "opex_components",
    "overnight_cost",
    "static_cost_components",
    "system_cost",
]

HOURS_PER_YEAR = 8760.0

# The components `opex` counts: those with a dispatch variable in pypsa's
# `variables.csv` carrying a cost.
OPEX_COMPONENTS = ("Generator", "Link", "Process", "Store", "StorageUnit")

# Cost type to the variable it prices, per component. A `{port}` is the port
# index of a Link or Process (`p0`, `p1`, ...). From `pypsa/data/variables.csv`.
_PRICED_VARIABLE: dict[str, dict[str, str]] = {
    "marginal_cost": {
        "Generator": "p",
        "Link": "p{port}",
        "Process": "p{port}",
        "Store": "p",
        "StorageUnit": "p_dispatch",
    },
    "marginal_cost_storage": {"Store": "e", "StorageUnit": "state_of_charge"},
    "marginal_cost_quadratic": {
        "Generator": "p",
        "Link": "p{port}",
        "Process": "p{port}",
        "Store": "p",
        "StorageUnit": "p_dispatch",
    },
    "spill_cost": {"StorageUnit": "spill"},
}

# Committable cost types: the variable they price and its snapshot weight.
_COMMITTABLE_VARIABLE: dict[str, tuple[str, Weighting]] = {
    "start_up_cost": ("start_up", "unit"),
    "shut_down_cost": ("shut_down", "unit"),
    "stand_by_cost": ("status", "objective"),
}

# Fixed order, for stable SQL.
_ALL_COST_TYPES: tuple[CostType, ...] = (
    "marginal_cost",
    "marginal_cost_storage",
    "marginal_cost_quadratic",
    "spill_cost",
    "start_up_cost",
    "shut_down_cost",
    "stand_by_cost",
)

Quantity = Literal["capex", "installed", "expanded", "fom", "overnight"]

# The attributes each static quantity reads: `nom` and `opt` are the nominal
# capacity and its optimum, `piece` the piecewise capex output.
_NEEDS: dict[Quantity, tuple[str, ...]] = {
    "capex": ("opt", "capital_cost", "overnight_cost", "discount_rate", "lifetime"),
    "installed": ("nom", "capital_cost", "overnight_cost", "discount_rate", "lifetime"),
    "expanded": (
        "nom",
        "opt",
        "capital_cost",
        "overnight_cost",
        "discount_rate",
        "lifetime",
    ),
    "fom": ("opt", "fom_cost"),
    "overnight": (
        "opt",
        "capital_cost",
        "overnight_cost",
        "discount_rate",
        "lifetime",
    ),
}


def static_cost_components(query: StatisticsQuery) -> tuple[str, ...]:
    """Return the components the static cost metrics count.

    Those are the ones with a nominal capacity.
    """
    return capacity_components(query)


def opex_components(query: StatisticsQuery) -> tuple[str, ...]:
    """Return the components `opex` counts."""
    requested = query.filters.components
    return tuple(
        c
        for c in (requested if requested is not None else OPEX_COMPONENTS)
        if c in OPEX_COMPONENTS
    )


def cost_unit(_ctx: Computation) -> str:
    """PyPSA labels every cost `currency`."""
    return "currency"


def capex(ctx: Computation) -> pd.DataFrame:
    """`<nom>_opt * (cost + piecewise)`, period-weighted."""
    return group_ports(ctx, _static_values(ctx, "capex"))


def installed_capex(ctx: Computation) -> pd.DataFrame:
    """`<nom> * cost`, period-weighted."""
    return group_ports(ctx, _static_values(ctx, "installed"))


def expanded_capex(ctx: Computation) -> pd.DataFrame:
    """`capex - installed_capex` per group, unclipped.

    Subtracted per asset before grouping, so an unexpanded asset cancels to
    exactly 0.
    """
    return group_ports(ctx, _static_values(ctx, "expanded"))


def fom(ctx: Computation) -> pd.DataFrame:
    """`<nom>_opt * fom_cost`, period-weighted."""
    return group_ports(ctx, _static_values(ctx, "fom"))


def overnight_cost(ctx: Computation) -> pd.DataFrame:
    """`<nom>_opt * overnight cost`, a one-off sum no period weighs."""
    return group_ports(ctx, _static_values(ctx, "overnight"))


def _combined(
    ctx: Computation, parts: list[tuple[int, str]], time_col: str | None = None
) -> str:
    """Return SQL summing grouped frames, each with a sign, a missing key counting 0."""
    keys = ", ".join(dimension_columns(ctx, time_col))
    union = " UNION ALL ".join(
        f"SELECT {keys}, {sign} * value AS value FROM ({part})"  # noqa: S608
        for sign, part in parts
    )
    return (
        f"SELECT {keys}, SUM(value) AS value FROM ({union}) "  # noqa: S608
        "GROUP BY ALL ORDER BY ALL"
    )


def _annuity(rate: str, lifetime: str) -> str:
    """PyPSA's `annuity` over SQL columns, `1/L` at r=0 and the limit for infinite L."""
    return (
        f"CASE WHEN isinf({lifetime}) THEN greatest({rate}, 0.0) "
        f"WHEN {rate} = 0 THEN 1.0 / {lifetime} "
        f"ELSE {rate} / (1.0 - pow(1.0 + {rate}, -{lifetime})) END"
    )


def _missing(column: str) -> str:
    return f"({column} IS NULL OR isnan({column}))"


def _period_years(reader: RecordReader) -> list[float]:
    """Each period's objective weight sum in years (one entry for a single period)."""
    frame = reader.query(
        f"SELECT SUM(objective) AS hours FROM {reader.snapshot_weightings} "  # noqa: S608
        "GROUP BY period ORDER BY period"
    )
    return [float(h) / HOURS_PER_YEAR for h in frame["hours"]]


def _base(ctx: Computation, c: str, quantity: Quantity) -> str | None:
    """Per-asset relation of `c`'s attributes for `quantity`, one row per scenario.

    Columns `name`, `scenario` and the attributes of `_NEEDS`. `None` when the
    type lacks one of them, which pypsa answers with an empty series.
    """
    reader = ctx.reader
    columns = reader.static_columns(c)
    specs = reader.attribute_specs(c)
    scenario, cross = scenario_scope(reader, reader.static_view(c))
    joins = [cross]
    selected = [f"{scenario} AS scenario"]
    for i, need in enumerate(_NEEDS[quantity]):
        alias = f"a{i}"
        if need in {"nom", "opt"}:
            attr = NOMINAL_ATTRS[c]
            if attr not in columns:
                return None
            if need == "opt":
                joins.append(
                    f'LEFT JOIN "{reader.output_view(f"{attr}_opt")}" {alias} '
                    f"ON {alias}.name "
                    f"= s.name AND {in_scenario(f'{alias}.scenario', scenario)}"
                )
                selected.append(f"COALESCE({alias}.value, 0.0) AS opt")
            else:
                value, join = scenario_input(reader, attr, scenario, alias)
                joins.append(join)
                selected.append(f"{value} AS nom")
            continue
        if need not in columns and need not in specs:
            return None
        spec = specs.get(need)
        default = None if spec is None else spec["default"]
        static = (
            None
            if need in columns
            else "NULL::DOUBLE"
            if default is None
            else repr(float(default))
        )
        value, join = scenario_input(reader, need, scenario, alias, static=static)
        joins.append(join)
        selected.append(f"{value} AS {need}")
    if quantity in {"capex", "expanded"}:
        joins.append(
            f'LEFT JOIN "{reader.output_view("capital_cost_piecewise_opt")}" pc '
            "ON pc.name = "
            f"s.name AND {in_scenario('pc.scenario', scenario)}"
        )
        selected.append("COALESCE(pc.value, 0.0) AS piece")
    return (
        f"SELECT s.name AS name, {', '.join(selected)} "  # noqa: S608
        f'FROM "{reader.static_view(c)}" s {" ".join(joins)}'
    )


def _check_periods(ctx: Computation, c: str, base: str, years: list[float]) -> None:
    """Refuse an overnight cost where the periods differ in length, as pypsa does."""
    if len(set(years)) <= 1:
        return
    found = ctx.reader.query(
        f"SELECT count(*) AS n FROM ({base}) WHERE NOT {_missing('overnight_cost')}"  # noqa: S608
    )
    if int(found["n"].iloc[0]):
        msg = (
            f"{c}: overnight_cost cannot be used when the investment periods "
            "have different durations, give capital_cost instead or use "
            "periods of equal duration"
        )
        raise StatisticsQueryError(msg)


def _check_derivable(ctx: Computation, c: str, base: str) -> None:
    """Refuse a capital cost that has no discount rate or lifetime to derive from."""
    bad = ctx.reader.query(
        f"SELECT DISTINCT name FROM ({base}) "  # noqa: S608
        f"WHERE {_missing('overnight_cost')} AND capital_cost != 0 "
        f"AND ({_missing('discount_rate')} OR {_missing('lifetime')}) ORDER BY name"
    )
    if len(bad):
        names = ", ".join(bad["name"].head(5))
        msg = (
            f"{c}: cannot derive overnight_cost for {names}, which have a "
            "capital_cost but no overnight_cost, and so need a discount_rate "
            "and a lifetime"
        )
        raise StatisticsQueryError(msg)


def _static_values(ctx: Computation, quantity: Quantity) -> str:
    """Per-port values of a static `quantity`: `PORT_COLUMNS` and `value`."""
    reader = ctx.reader
    years = _period_years(reader)
    nyears = years[0] if years else 1.0
    mean_years = sum(years) / len(years) if years else 1.0
    parts = []
    for c in ctx.components:
        base = _base(ctx, c, quantity)
        if base is None:
            continue
        if quantity in {"capex", "installed", "expanded"}:
            _check_periods(ctx, c, base, years)
        if quantity == "overnight":
            _check_derivable(ctx, c, base)
        parts.append(
            f"SELECT {lit(c)} AS component, name, scenario, "  # noqa: S608
            f"{_quantity_sql(quantity, nyears, mean_years)} AS v FROM ({base})"
        )
    if not parts:
        parts.append(
            "SELECT NULL::VARCHAR AS component, NULL::VARCHAR AS name, "
            "NULL::VARCHAR AS scenario, NULL::DOUBLE AS v WHERE FALSE"
        )
    period, expand = period_expansion(reader)
    weighted = reader.meta.multi_period and quantity != "overnight"
    weight = " * pw.objective" if weighted else ""
    return (
        "SELECT p.component, p.scenario, "  # noqa: S608
        f"{period} AS period, p.name, p.bus, p.bus_carrier, p.carrier, "
        f"n.v{weight} AS value "
        f"FROM {ctx.ports} p JOIN ({' UNION ALL '.join(parts)}) n "
        "ON n.component = p.component AND n.name = p.name "
        f"AND n.scenario IS NOT DISTINCT FROM p.scenario {expand}"
    )


def _quantity_sql(quantity: Quantity, nyears: float, mean_years: float) -> str:
    """Return the per-asset SQL of `quantity` over the columns of `_base`."""
    annual = (
        f"CASE WHEN {_missing('overnight_cost')} THEN capital_cost "
        f"ELSE overnight_cost * {_annuity('discount_rate', 'lifetime')} "
        f"* {nyears!r} END"
    )
    match quantity:
        case "capex":
            return f"opt * ({annual} + piece)"
        case "installed":
            return f"nom * ({annual})"
        case "expanded":
            return f"opt * ({annual} + piece) - nom * ({annual})"
        case "fom":
            return "opt * fom_cost"
        case "overnight":
            # A zero annuity divides to inf, as pypsa's capital/0 does.
            derived = (
                f"capital_cost / ({_annuity('discount_rate', 'lifetime')} "
                f"* {mean_years!r})"
            )
            return (
                f"opt * CASE WHEN {_missing('overnight_cost')} "
                f"THEN {derived} ELSE overnight_cost END"
            )


def opex(ctx: Computation) -> pd.DataFrame:
    """Dispatch times switchable cost per cost type, period-weighted."""
    return group_ports(ctx, *_opex_values(ctx, _opex_mode(ctx)))


def _opex_mode(ctx: Computation) -> TimeMode:
    return ctx.query.groupby_time or "sum"


def _opex_values(ctx: Computation, mode: TimeMode) -> tuple[str, str | None]:
    """Return the opex relation and its time column, ready for `group_sql`."""
    query = ctx.query
    reader = ctx.reader
    wanted = query.cost_types if query.cost_types is not None else _ALL_COST_TYPES
    components = [c for c in ctx.components if c in OPEX_COMPONENTS]
    types = [t for t in _ALL_COST_TYPES if t in wanted]
    whole = (
        ctx.shared_ports
        and mode != "none"
        and query.step is None
        and not window_is_set(query.window)
    )
    window = window_sql(ctx, query.window)
    kept: list[str] = []
    reduced: list[str] = []
    time_col: str | None = None
    scanned: dict[str, Members] = {}
    for cost_type in types:
        if cost_type in _COMMITTABLE_VARIABLE and not any(
            _commits(reader, c) for c in components
        ):
            continue
        # A kept table answers without asking what the cost type prices.
        if whole:
            table = sums.product_sums(
                reader, f"opex_{cost_type}", partial(_kept_opex, reader, cost_type)
            )
            if table is not None:
                mine = sums.restriction([(c, None) for c in components])
                part = (table, "s.value", "p.pid", f"({mine or 'FALSE'})")
                weighting = _weighting(cost_type)
                kept.append(
                    operation.from_sums(
                        ctx, [part], mode, weighting, per_period="objective"
                    )
                )
                continue
        priced = _priced_ports(reader, ctx.ports, cost_type, components)
        if not priced.members:
            continue
        if (
            cost_type == "marginal_cost_quadratic"
            and scanned.get("marginal_cost") == priced.members
            and not _varies(reader, priced)
        ):
            # Only zeros, for rows the scan of the marginal cost holds already.
            continue
        scanned[cost_type] = priced.members
        weighting = priced.weighting
        passed = _pass(reader, priced, window=window)
        weighted, time_col = weight_time_ports(
            ctx,
            "SELECT o.pid AS pid, t.period AS period, t.snapshot AS snapshot, "  # noqa: S608
            f"o.value AS value FROM ({passed}) o "
            f"JOIN {reader.tables.snapshots()} t ON t.sid = o.sid",
            weighting=weighting,
            mode=mode,
            step=query.step,
            window=query.window,
        )
        reduced.append(weighted)
    if not kept and not reduced:
        reduced_empty, time_col = weight_time_ports(
            ctx,
            empty_values(ctx),
            weighting="objective",
            mode=mode,
            step=query.step,
            window=query.window,
        )
        reduced.append(reduced_empty)
    if reduced and reader.meta.multi_period:
        union = " UNION ALL ".join(f"SELECT * FROM ({r})" for r in reduced)  # noqa: S608
        weighed = (
            f"SELECT v.* REPLACE (v.value * pwt.objective AS value) FROM ({union}) v "  # noqa: S608
            f'JOIN "{reader.period_weightings}" pwt ON pwt.period = v.period'
        )
        reduced = [weighed]
    union = " UNION ALL ".join(f"SELECT * FROM ({r})" for r in kept + reduced)  # noqa: S608
    return union, time_col


@dataclass(frozen=True)
class _Priced:
    """The ports one cost type prices, over a table of ports."""

    cost_type: str
    ports: str
    # Record attribute to the ports whose dispatch it holds.
    members: Members
    # `pid, aid, name, scenario, component, port_index, cost`: the static cost.
    facts: str
    weighting: Weighting


def _weighting(cost_type: str) -> Weighting:
    """Return the snapshot weighting of `cost_type`."""
    committed = _COMMITTABLE_VARIABLE.get(cost_type)
    return "objective" if committed is None else committed[1]


def _commits(reader: RecordReader, c: str) -> bool:
    """Whether `c` has a committable asset."""
    if "committable" not in reader.static_columns(c):
        return False
    view = reader.static_view(c)
    return not reader.query(f'SELECT 1 FROM "{view}" WHERE committable LIMIT 1').empty  # noqa: S608


def _priced_ports(
    reader: RecordReader, ports: str, cost_type: CostType, components: Sequence[str]
) -> _Priced:
    """Return what `cost_type` prices among the rows of `ports` of `components`."""
    stochastic = reader.meta.stochastic
    scenario = "p.scenario"
    members: Members = {}
    facts: list[str] = []
    for c in components:
        columns = reader.static_columns(c)
        specs = reader.attribute_specs(c)
        if cost_type not in columns and cost_type not in specs:
            continue
        committable = cost_type in _COMMITTABLE_VARIABLE
        if committable:
            variable = _COMMITTABLE_VARIABLE[cost_type][0]
            # A type without a committable asset needs no series.
            if not _commits(reader, c):
                continue
        else:
            variable = _PRICED_VARIABLE[cost_type].get(c, "")
            if not variable:
                continue
        spec = specs.get(cost_type)
        default = None if spec is None else spec["default"]
        static = (
            f"CAST(s.{cost_type} AS DOUBLE)"
            if cost_type in columns
            else "0.0"
            if default is None
            else repr(float(default))
        )
        indices = [0]
        if "{port}" in variable:
            found = reader.query(
                f"SELECT DISTINCT port_index FROM {ports} "  # noqa: S608
                f"WHERE component = {lit(c)} ORDER BY port_index"
            )
            indices = [int(port) for port in found["port_index"]]
        read = []
        for port in indices:
            address = reader.views.series_address(c, variable.format(port=port))
            if address is not None:
                read.append((address[0], port))
        if not read:
            continue
        view = reader.static_view(c)
        only = (
            f' WHERE p.name IN (SELECT name FROM "{view}" WHERE committable)'  # noqa: S608
            if committable
            else ""
        )
        cost = reader.attribute_view(cost_type)
        held = sums.restriction([(c, port) for _, port in read])
        select = (
            "SELECT p.pid, p.aid, p.name, p.scenario, p.component, p.port_index, "  # noqa: S608
            f"COALESCE(st.value, {static}) AS cost "
            f"FROM (SELECT * FROM {ports} p WHERE {held}) p "
            f'LEFT JOIN "{cost}" st ON st.name = p.name AND st.snapshot IS NULL '
            f"AND {in_scenario('st.scenario', scenario, stochastic=stochastic)} "
            f'LEFT JOIN "{view}" s ON s.name = p.name '
            f"AND {in_scenario('s.scenario', scenario, stochastic=stochastic)}{only}"
        )
        facts.append(select)
        for record, port in read:
            members.setdefault(record, []).append((c, port))
    select = " UNION ALL ".join(facts)
    return _Priced(cost_type, ports, members, select, _weighting(cost_type))


def _varying(reader: RecordReader, priced: _Priced) -> str:
    """Return the condition on `facts` rows that only a pass can multiply.

    Those have a cost per snapshot or a piecewise output, or a quadratic cost
    other than 0.
    """
    views = (
        reader.attribute_view(priced.cost_type),
        reader.output_view(f"{priced.cost_type}_piecewise_opt"),
    )
    terms = [
        f'name IN (SELECT name FROM "{view}" WHERE snapshot IS NOT NULL)'  # noqa: S608
        for view in views
    ]
    if priced.cost_type == "marginal_cost_quadratic":
        terms.append("cost <> 0")
    return f"COALESCE({' OR '.join(terms)}, FALSE)"


def _varies(reader: RecordReader, priced: _Priced) -> bool:
    """Whether some row of `priced` meets `_varying`."""
    sql = f"SELECT 1 FROM ({priced.facts}) WHERE {_varying(reader, priced)} LIMIT 1"  # noqa: S608
    return not reader.query(sql).empty


def _pass(
    reader: RecordReader,
    priced: _Priced,
    *,
    window: str = "",
    only: str = "TRUE",
) -> str:
    """Return `pid, sid, period, value, w`: the dispatch times its cost.

    `only` restricts the `facts` rows, and `w` is the weighting of `priced`.
    """
    weight = "1.0" if priced.weighting == "unit" else f"t.{priced.weighting}"
    # Inlined, each use would plan the joins of `facts` again.
    given = (
        "WITH wanted AS MATERIALIZED "  # noqa: S608
        f"(SELECT * FROM ({priced.facts}) WHERE {only})"
    )
    scans = [
        sums.matched(
            reader,
            record,
            f"(SELECT * FROM {priced.ports} p WHERE ({sums.restriction(held)}) "  # noqa: S608
            "AND pid IN (SELECT pid FROM wanted))",
            "m.pid AS pid, t.sid AS sid, t.period AS period, s.value AS value, "
            f"{weight} AS w",
            window=window,
            given=given,
        )
        for record, held in priced.members.items()
    ]
    assets = "SELECT DISTINCT aid, name, scenario FROM wanted"
    cost = sums.asset_series(reader, reader.attribute_view(priced.cost_type), assets)
    piece = sums.asset_series(
        reader,
        reader.output_view(f"{priced.cost_type}_piecewise_opt"),
        assets,
    )
    power = (
        "x.value * x.value"
        if priced.cost_type == "marginal_cost_quadratic"
        else "x.value"
    )
    return (
        f"{given} SELECT x.pid, x.sid, x.period, "  # noqa: S608
        f"{power} * (COALESCE(ts.value, f.cost) + COALESCE(pc.value, 0.0)) AS value, "
        f"x.w FROM ({' UNION ALL '.join(scans)}) x "
        "JOIN wanted f ON f.pid = x.pid "
        f"LEFT JOIN ({cost}) ts ON ts.aid = f.aid AND ts.sid = x.sid "
        f"LEFT JOIN ({piece}) pc ON pc.aid = f.aid AND pc.sid = x.sid"
    )


def _kept_opex(reader: RecordReader, cost_type: CostType) -> str:
    """Return the weighted cost of `cost_type` for every port it prices.

    A port with a constant cost multiplies its kept sum of the dispatch.
    """
    priced = _priced_ports(
        reader,
        reader.tables.ports(),
        cost_type,
        [c for c in OPEX_COMPONENTS if c in reader.components],
    )
    if not priced.members:
        return (
            "SELECT NULL::BIGINT AS pid, NULL::BIGINT AS period, "
            "NULL::DOUBLE AS value WHERE FALSE"
        )
    # Only a quadratic cost of 0 lets a port multiply a kept sum.
    varying = _varying(reader, priced)
    found = reader.query(
        f"SELECT DISTINCT component, port_index, {varying} AS varies "  # noqa: S608
        f"FROM ({priced.facts})"
    )
    kinds = zip(
        found["component"],
        found["port_index"].astype(int),
        found["varies"].astype(bool),
        strict=True,
    )
    constant: set[tuple[str, int]] = set()
    passing = False
    for c, port, varies in kinds:
        if varies:
            passing = True
        else:
            constant.add((c, port))
    facts = f"SELECT * FROM ({priced.facts}) WHERE NOT ({varying})"  # noqa: S608
    selects: list[str] = []
    for record, held in priced.members.items():
        if constant.isdisjoint(held):
            continue
        table = sums.port_sums(reader, record, priced.weighting)
        if table is None:
            selects.clear()
            varying, passing = "TRUE", True
            break
        selects.append(
            f"SELECT s.pid, s.period, s.net * p.cost AS value FROM {table} s "  # noqa: S608
            f"JOIN ({facts}) p ON p.pid = s.pid WHERE {sums.restriction(held)}"
        )
    # Without a row to sum, the empty pass gives the table its columns.
    if passing or not selects:
        passed = _pass(reader, priced, only=varying)
        selects.append(f"SELECT pid, period, value * w AS value FROM ({passed})")  # noqa: S608
    return " UNION ALL ".join(selects)


def system_cost(ctx: Computation) -> pd.DataFrame:
    """Capex + fom + opex, a group missing from one part counting 0.

    pypsa's `system_cost` passes `groupby_time` to `opex` alone and treats
    `False` as `"sum"` (deprecated), so `none` means `sum` here.
    """
    mode: TimeMode = "sum" if _opex_mode(ctx) == "none" else _opex_mode(ctx)
    values, time_col = _opex_values(ctx, mode)
    capex = group_sql(ctx, _static_values(ctx, "capex"))
    fom = group_sql(ctx, _static_values(ctx, "fom"))
    if time_col is not None or window_is_set(ctx.query.window):
        capex, fom = (
            _in_windowed_periods(ctx, part, time_col) for part in (capex, fom)
        )
    return ctx.reader.query(
        _combined(
            ctx,
            [(1, capex), (1, fom), (1, group_sql(ctx, values, time_col))],
            time_col,
        )
    )


def _in_windowed_periods(ctx: Computation, grouped: str, time_col: str | None) -> str:
    """Return a static cost frame kept for the periods the window intersects.

    Capex and fom are per-period statics: a period the window touches keeps
    its full cost, one it misses drops it. With a step the cost lands in the
    period's first bucket.
    """
    query = ctx.query
    firsts = first_buckets(ctx, query.step, query.window)
    on = same_key("f.period", "g.period", varies=ctx.reader.meta.multi_period)
    columns = "g.*, f.step" if time_col is not None else "g.*"
    return f"SELECT {columns} FROM ({grouped}) g JOIN ({firsts}) f ON {on}"  # noqa: S608
