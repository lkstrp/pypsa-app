"""Market metrics: revenue, market value and bus prices.

Mirrors pypsa's `n.statistics.revenue`, `market_value` and `prices`. The price
of a bus is its `marginal_price` output series, and a bus the record holds no
price for reads 0, as pypsa's `reindex(fill_value=0)` does.

`revenue` is `clip(sign * p<port>) * marginal_price(bus of the port)` per asset
port and snapshot, weighted by `objective` (no period weighting). `direction`
clips the dispatch before the price multiplies it, `input` at 0 from above,
`output` from below, `both` not at all.

`market_value` is revenue over `|operation|`, with the denominator's options
forced as pypsa does (`generators` weights, `at_port=[0]`, no `bus_carrier`,
the query's carrier filter and grouping). Its default `groupby_time` is `mean`.

`prices` is a bus's `sum(objective * w * price) / sum(objective * w)` per
period (pypsa sums across periods, the registered `prices-per-period`
divergence). `w` is the bus's withdrawal per snapshot under `load` weighting,
where a bus no asset withdraws from counts 1 and a bus that withdraws nothing
has no price, and 1 under `time`. A group's price combines its buses as
`sum(price * b) / sum(b)` with `b = sum(objective * w)`. With a `step` the
numerator and denominator are bucketed first and divided per bucket.

Load-weighted prices keep two tables per record: `bus_withdrawal`, the
withdrawal per bus and snapshot, and `bus_price_sums`, the numerator and
denominator of the whole axis. A step joins the former to the prices, a window
scans the record.
"""

from __future__ import annotations

import logging
from functools import partial
from typing import TYPE_CHECKING

import numpy as np

from recordstats import operation, sums
from recordstats.aggregate import (
    bucketed_weightings,
    dimension_columns,
    fine_sum,
    group_sql,
    window_is_set,
    window_sql,
)
from recordstats.assets import (
    STAT_PORTS_ANY,
    Computation,
    lit,
    prepare,
    same_key,
)
from recordstats.errors import RecordReadError
from recordstats.query import COMPONENTS, StatisticsQuery
from recordstats.vocabulary import StatisticsFilters

if TYPE_CHECKING:
    import pandas as pd
    from duckdb import DuckDBPyConnection

    from recordstats.aggregate import TimeMode
    from recordstats.reader import RecordReader
    from recordstats.sums import Members

logger = logging.getLogger(__name__)

__all__ = [
    "bus_price_sums",
    "bus_withdrawal",
    "market_value",
    "market_value_unit",
    "prices",
    "prices_unit",
    "revenue",
]

# Clip of the signed dispatch `x` before the price multiplies it.
_DIRECTION_CLIP = {
    "input": "LEAST({x}, 0.0)",
    "output": "GREATEST({x}, 0.0)",
    "both": "{x}",
}


STAT_PRICE = "stat_price"
_STAT_PRICE_SUMS = "stat_price_sums"

# bid, scenario, sid and w.
_WITHDRAWAL_ROW_BYTES = 40
# bid, scenario, period, a and b.
_PRICE_SUM_ROW_BYTES = 40
# The fixed-point grid of a withdrawal and the magnitude it holds.
_W_SCALE = 2.0**80
_W_LIMIT = 2.0**30


def _price_rows(reader: RecordReader) -> str:
    """Return every bus price, its scenario never shared (NULL)."""
    output = reader.output_view("marginal_price")
    if reader.meta.stochastic:
        # A union, as an `OR` in a join condition makes DuckDB plan a nested loop.
        return (
            "SELECT name, snapshot, period, scenario, value "  # noqa: S608
            f'FROM "{output}" WHERE scenario IS NOT NULL UNION ALL '
            "SELECT m.name, m.snapshot, m.period, sc.scenario, m.value "
            f'FROM "{output}" m CROSS JOIN "{reader.scenario_weightings}" sc '
            "WHERE m.scenario IS NULL"
        )
    return (
        "SELECT name, snapshot, period, NULL::VARCHAR AS scenario, value "  # noqa: S608
        f'FROM "{output}"'
    )


def _bus_prices(reader: RecordReader, buses: str) -> str:
    """Return `bid, scenario, sid, value`: the stored bus prices on numbers."""
    period = same_key("r.period", "t.period", varies=reader.meta.multi_period)
    return (
        "SELECT b.bid AS bid, r.scenario AS scenario, t.sid AS sid, r.value AS value "  # noqa: S608
        f"FROM ({_price_rows(reader)}) r JOIN {buses} b ON b.name = r.name "
        f"JOIN {reader.tables.snapshots()} t ON t.snapshot = r.snapshot AND {period}"
    )


def _price_view(ctx: Computation) -> str:
    """Return the `stat_price` view: every bus price with its bus number."""
    ctx.reader.query(
        f"CREATE OR REPLACE TEMP VIEW {STAT_PRICE} AS SELECT b.bid, s.* "  # noqa: S608
        f"FROM ({_price_rows(ctx.reader)}) s JOIN {ctx.buses} b ON b.name = s.name"
    )
    return STAT_PRICE


def _same_period_scenario(ctx: Computation, left: str, right: str) -> str:
    """Join conditions matching `left` to `right` on period and scenario.

    A key the record never varies is dropped (`same_key`).
    """
    meta = ctx.reader.meta
    period = same_key(f"{left}.period", f"{right}.period", varies=meta.multi_period)
    scenario = same_key(f"{left}.scenario", f"{right}.scenario", varies=meta.stochastic)
    return f"{period} AND {scenario}"


def _priced(
    reader: RecordReader,
    ports: str,
    buses: str,
    members: Members,
    *,
    window: str = "",
) -> str:
    """Return `pid, sid, period, x, price, w` of the dispatch of `members`.

    `x` is the signed dispatch, `price` the one at the port's bus and `w` the
    `objective` weighting. The price joins once over the port number.
    """
    scans = [
        sums.matched(
            reader,
            record,
            f"(SELECT * FROM {ports} p WHERE {sums.restriction(held)})",  # noqa: S608
            "m.pid AS pid, t.sid AS sid, t.period AS period, s.value AS value, "
            "t.objective AS w",
            window=window,
        )
        for record, held in members.items()
    ]
    union = " UNION ALL ".join(scans)
    price = _bus_prices(reader, buses)
    scenario = same_key("mp.scenario", "p.scenario", varies=reader.meta.stochastic)
    return (
        "SELECT x.pid AS pid, x.sid AS sid, x.period AS period, "  # noqa: S608
        "p.sign * x.value AS x, COALESCE(mp.value, 0.0) AS price, x.w AS w "
        f"FROM ({union}) x "
        # `at_port` may hold a port twice, which the scan has counted once.
        f"JOIN {ports} p ON p.pid = x.pid "
        # Materialized, as DuckDB 2.0.0 fails on this join with an internal error.
        f"LEFT JOIN (WITH q AS MATERIALIZED ({price}) SELECT * FROM q) mp "
        f"ON mp.bid = p.bid AND mp.sid = x.sid AND {scenario}"
    )


def _revenue_pieces(ctx: Computation) -> list[str]:
    """Return the priced dispatch of every asset port, as one relation."""
    members = operation.dispatch_ports(ctx)
    if not members:
        return []
    clip = _DIRECTION_CLIP[ctx.query.direction or "both"]
    priced = _priced(
        ctx.reader,
        ctx.ports,
        ctx.buses,
        members,
        window=window_sql(ctx, ctx.query.window),
    )
    return [
        (
            "SELECT u.pid AS pid, t.period AS period, t.snapshot AS snapshot, "  # noqa: S608
            f"{clip.format(x='u.x')} * u.price AS value FROM ({priced}) u "
            f"JOIN {ctx.reader.tables.snapshots()} t ON t.sid = u.sid"
        )
    ]


def _kept_revenue(reader: RecordReader) -> str:
    """Return the weighted revenue of every port, one column per direction."""
    ports = reader.tables.ports()
    members = sums.port_members(reader, ports)
    if not members:
        return (
            "SELECT NULL::BIGINT AS pid, NULL::BIGINT AS period, "
            + ", ".join(f"NULL::DOUBLE AS d_{d}" for d in _DIRECTION_CLIP)
            + " WHERE FALSE"
        )
    columns = ", ".join(
        f"{clip.format(x='x')} * price * w AS d_{direction}"
        for direction, clip in _DIRECTION_CLIP.items()
    )
    priced = _priced(reader, ports, reader.tables.buses(), members)
    return f"SELECT pid, period, {columns} FROM ({priced})"  # noqa: S608


def _grouped_revenue(ctx: Computation, default: TimeMode) -> pd.DataFrame:
    """Revenue per group, from the kept sums where they hold the query's reduction."""
    if ctx.shared_ports and sums.answers(ctx):
        table = sums.product_sums(
            ctx.reader, "revenue", partial(_kept_revenue, ctx.reader), total=fine_sum
        )
        if table is not None:
            direction = ctx.query.direction or "both"
            mine = sums.restriction([(c, None) for c in ctx.components])
            part = (table, f"s.d_{direction}", "p.pid", f"({mine or 'FALSE'})")
            mode = ctx.query.groupby_time or default
            relation = operation.from_sums(ctx, [part], mode, "objective")
            return ctx.reader.query(group_sql(ctx, relation))
    pieces = _revenue_pieces(ctx)
    return operation.grouped(ctx, pieces, default, "objective", total=fine_sum)


def revenue(ctx: Computation) -> pd.DataFrame:
    """Net revenue per asset port, the dispatch priced at its bus."""
    return _grouped_revenue(ctx, "sum")


def _denominator_query(ctx: Computation) -> StatisticsQuery:
    """Return the query pypsa forces on the market value's denominator."""
    filters = ctx.query.filters.model_copy(update={"at_port": [0], "bus_carrier": None})
    groupby = False if ctx.groupby is None else list(ctx.groupby)
    return ctx.query.model_copy(update={"filters": filters, "groupby": groupby})


def market_value(ctx: Computation) -> pd.DataFrame:
    """Revenue over the operation of the same group, mean over time by default."""
    numerator = _grouped_revenue(ctx, "mean")
    # `prepare` rebuilds `stat_ports`, so the numerator is fetched first.
    denominator_ctx = prepare(
        ctx.reader,
        _denominator_query(ctx),
        ctx.components,
        None,
        check_groupby=False,
    )
    operated, _ = operation.operation_frame(denominator_ctx, total=fine_sum)
    denominator = ctx.reader.query(operated)
    keys = [c for c in numerator.columns if c != "value"]
    both = numerator.merge(denominator, on=keys, suffixes=("_revenue", "_operation"))
    with np.errstate(divide="ignore", invalid="ignore"):
        value = both["value_revenue"].to_numpy(float) / both[
            "value_operation"
        ].to_numpy(float)
    return both[keys].assign(value=value)


def market_value_unit(_ctx: Computation) -> str:
    """PyPSA labels a market value per unit of the operational variable."""
    return "currency / operational unit"


def _bus_carriers(bus_carrier: str | list[str] | None) -> list[str] | None:
    if bus_carrier is None:
        return None
    return [bus_carrier] if isinstance(bus_carrier, str) else list(bus_carrier)


def _carrier_where(bus_carrier: str | list[str] | None) -> str:
    """Return the `WHERE` clause keeping the buses of the asked carriers."""
    wanted = _bus_carriers(bus_carrier)
    if wanted is None:
        return ""
    return f" WHERE carrier IN ({', '.join(lit(c) for c in wanted) or 'NULL'})"


def _priced_spine(ctx: Computation) -> str:
    """Every (bus, scenario, snapshot) of the query's window with its price."""
    reader = ctx.reader
    query = ctx.query
    where = _carrier_where(query.filters.bus_carrier)
    scenario = "sc.scenario" if reader.meta.stochastic else "NULL::VARCHAR"
    cross = (
        f'CROSS JOIN "{reader.scenario_weightings}" sc'
        if reader.meta.stochastic
        else ""
    )
    price = _price_view(ctx)
    return (
        "SELECT s.bus AS bus, s.scenario AS scenario, s.period AS period, "  # noqa: S608
        "s.snapshot AS snapshot, COALESCE(mp.value, 0.0) AS price FROM ("
        "SELECT b.name AS bus, b.bid AS bid, "
        f"{scenario} AS scenario, sw.period AS period, sw.snapshot AS snapshot "
        f"FROM (SELECT name, bid, carrier FROM {ctx.buses}{where}) b CROSS JOIN "
        f"({bucketed_weightings(ctx, query.step, query.window)}) sw {cross}) s "
        f"LEFT JOIN {price} mp ON mp.bid = s.bid AND mp.snapshot = s.snapshot "
        f"AND {_same_period_scenario(ctx, 'mp', 's')}"
    )


def _withdrawals(reader: RecordReader, ports: str, *, window: str = "") -> str:
    """Return `bid, scenario, sid, w`: what `ports` withdraw per bus and snapshot.

    `ports` are rows of `RecordTables.ports` or `stat_ports`. Only rows with a
    `w` other than 0 are kept.
    """
    selects = [
        sums.matched(
            reader,
            record,
            # `owner`, as the join has a `scenario` of its own.
            f"(SELECT *, scenario AS owner FROM {ports} p "  # noqa: S608
            f"WHERE {sums.restriction(members)})",
            "m.bid AS bid, m.owner AS scenario, t.sid AS sid, "
            "GREATEST(-(m.sign * s.value), 0.0) AS v",
            window=window,
            carried=("bid", "sign", "owner"),
        )
        for record, members in sums.port_members(reader, ports).items()
    ]
    union = " UNION ALL ".join(selects) or (
        "SELECT NULL::BIGINT AS bid, NULL::VARCHAR AS scenario, "
        "NULL::BIGINT AS sid, NULL::DOUBLE AS v WHERE FALSE"
    )
    # `exact_sum` without its tiers, which cost twice as much over these rows.
    scale = repr(_W_SCALE)
    return (
        "SELECT * FROM (SELECT bid, scenario, sid, CASE WHEN bool_or(q IS NULL) "  # noqa: S608
        f"THEN SUM(v) ELSE CAST(SUM(q) AS DOUBLE) / {scale} END AS w FROM ("
        f"SELECT bid, scenario, sid, v, CASE WHEN v < {_W_LIMIT!r} "
        f"THEN CAST(v * {scale} AS HUGEINT) END AS q FROM ({union}) WHERE v <> 0) "
        "GROUP BY bid, scenario, sid) WHERE w <> 0"
    )


def _connected(ports: str) -> str:
    """Return the `bid` of every bus a port of `ports` sits on."""
    return f"SELECT bid FROM {ports} WHERE bid IS NOT NULL"  # noqa: S608


def _active_on(ports: str, buses: str) -> str:
    """Return the ports of `ports` that can withdraw from `buses`."""
    return f"(SELECT * FROM {ports} WHERE active AND bid IN ({buses}))"  # noqa: S608


def _price_sums(
    reader: RecordReader,
    weights: str,
    buses: str,
    withdrawals: tuple[str, str] | None,
) -> str:
    """Return `bid, scenario, period, bucket, a, b` of every bus of `buses`.

    `weights` selects `sid, period, bucket, objective` and `buses` the `bid`.
    `withdrawals` is the relation `bid, scenario, sid, w` and the select of the
    buses an asset sits on: those weigh `w`, all others 1. `None` weighs every
    bus 1.
    """
    meta = reader.meta
    scenarios = (
        f'SELECT scenario FROM "{reader.scenario_weightings}"'  # noqa: S608
        if meta.stochastic
        else "SELECT NULL::VARCHAR AS scenario"
    )
    nothing = (
        "SELECT NULL::BIGINT AS bid, NULL::VARCHAR AS scenario, "
        "NULL::BIGINT AS sid, NULL::DOUBLE AS w WHERE FALSE"
    )
    rows, connected = withdrawals or (
        f"({nothing})",
        "SELECT NULL::BIGINT AS bid WHERE FALSE",
    )

    def on(other: str) -> str:
        scenario = same_key(f"{other}.scenario", "s.scenario", varies=meta.stochastic)
        period = same_key(f"{other}.period", "s.period", varies=meta.multi_period)
        return (
            f"{other}.bid = s.bid AND {other}.bucket = s.bucket "
            f"AND {scenario} AND {period}"
        )

    priced = same_key("p.scenario", "w.scenario", varies=meta.stochastic)
    return (
        f"WITH sw AS ({weights}), n AS ({buses}), c AS ({connected}), "  # noqa: S608
        f"p AS (SELECT * FROM ({_bus_prices(reader, reader.tables.buses())}) "
        "WHERE bid IN (SELECT bid FROM n)), "
        "s AS (SELECT n.bid, sc.scenario, k.period, k.bucket, k.total, "
        "n.bid IN (SELECT bid FROM c) AS held FROM n "
        f"CROSS JOIN ({scenarios}) sc CROSS JOIN (SELECT period, bucket, "
        f"{fine_sum('objective')} AS total FROM sw GROUP BY period, bucket) k), "
        # The buses that weigh 1.
        "u AS (SELECT p.bid, p.scenario, sw.period, sw.bucket, "
        f"{fine_sum('sw.objective * p.value')} AS a FROM p JOIN sw ON sw.sid = p.sid "
        "WHERE p.bid NOT IN (SELECT bid FROM c) GROUP BY ALL), "
        "h AS (SELECT w.bid, w.scenario, sw.period, sw.bucket, "
        f"{fine_sum('sw.objective * w.w * COALESCE(p.value, 0.0)')} AS a, "
        f"{fine_sum('sw.objective * w.w')} AS b FROM {rows} w "
        "JOIN sw ON sw.sid = w.sid "
        f"LEFT JOIN p ON p.bid = w.bid AND p.sid = w.sid AND {priced} "
        "WHERE w.bid IN (SELECT bid FROM n) GROUP BY ALL) "
        "SELECT s.bid, s.scenario, s.period, s.bucket, "
        "COALESCE(CASE WHEN s.held THEN h.a ELSE u.a END, 0.0) AS a, "
        "CASE WHEN s.held THEN COALESCE(h.b, 0.0) ELSE s.total END AS b FROM s "
        f"LEFT JOIN u ON {on('u')} LEFT JOIN h ON {on('h')}"
    )


def bus_withdrawal(reader: RecordReader) -> str | None:
    """Return the table `bid, scenario, sid, w` of the active ports' withdrawal.

    `w` is what a bus's assets withdraw in a snapshot, and a row without
    withdrawal is absent. `None` when the table is over the limit or some file
    it reads cannot be read.
    """
    try:
        ports = reader.tables.ports()
        snapshots = reader.tables.snapshots()
        rows = reader.query(
            "SELECT (SELECT count(*) FROM (SELECT DISTINCT bid, scenario "  # noqa: S608
            f"FROM {ports} WHERE active AND bid IS NOT NULL)) "
            f"* (SELECT count(*) FROM {snapshots}) AS n"
        )

        def build(cursor: DuckDBPyConnection, table: str) -> None:
            asked = _active_on(ports, _connected(ports))
            cursor.execute(f"CREATE TABLE {table} AS {_withdrawals(reader, asked)}")

        return reader.tables.kept(
            "bus_withdrawal", int(rows["n"].iloc[0]), _WITHDRAWAL_ROW_BYTES, build
        )
    except RecordReadError:
        logger.warning("bus_withdrawal is not kept, scanning instead", exc_info=True)
        return None


def bus_price_sums(reader: RecordReader) -> str | None:
    """Return the table `bid, scenario, period, a, b` of every bus.

    `a / b` is the load-weighted price over the whole axis. `None` as for
    `bus_withdrawal`.
    """
    try:
        buses = reader.tables.buses()
        periods = max(1, len(reader.meta.periods))
        scenarios = (
            f'(SELECT count(*) FROM "{reader.scenario_weightings}")'  # noqa: S608
            if reader.meta.stochastic
            else "1"
        )
        count = reader.query(f"SELECT count(*) * {scenarios} AS n FROM {buses}")  # noqa: S608

        def build(cursor: DuckDBPyConnection, table: str) -> None:
            ports = reader.tables.ports()
            rows = bus_withdrawal(reader)
            if rows is None:
                asked = _active_on(ports, _connected(ports))
                rows = f"({_withdrawals(reader, asked)})"
            weights = (
                "SELECT sid, period, 0 AS bucket, objective "  # noqa: S608
                f"FROM {reader.tables.snapshots()}"
            )
            priced = _price_sums(
                reader,
                weights,
                f"SELECT bid FROM {buses}",  # noqa: S608
                (rows, _connected(ports)),
            )
            cursor.execute(
                f"CREATE TABLE {table} AS "  # noqa: S608
                f"SELECT bid, scenario, period, a, b FROM ({priced})"
            )

        return reader.tables.kept(
            "bus_price_sums",
            int(count["n"].iloc[0]) * periods,
            _PRICE_SUM_ROW_BYTES,
            build,
        )
    except RecordReadError:
        logger.warning("bus_price_sums is not kept, scanning instead", exc_info=True)
        return None


def _scanned_withdrawals(ctx: Computation, buses: str) -> tuple[str, str]:
    """`_price_sums`' withdrawals of the query's window, from one scan."""
    reader = ctx.reader
    window = window_sql(ctx, ctx.query.window)
    if ctx.shared_ports:
        ports = reader.tables.ports()
        asked, on_any = _active_on(ports, buses), ports
    else:
        # Reads the ports of the asked buses only, so a file of another does not
        # refuse the query.
        asked = prepare(
            reader,
            StatisticsQuery(
                metric="withdrawal",
                networks=ctx.query.networks,
                filters=StatisticsFilters(
                    bus_carrier=_bus_carriers(ctx.query.filters.bus_carrier),
                    at_port="all",
                ),
            ),
            COMPONENTS,
            ("bus",),
            check_groupby=False,
        ).ports
        on_any = STAT_PORTS_ANY
    return f"({_withdrawals(reader, asked, window=window)})", _connected(on_any)


def _per_bus(ctx: Computation) -> str:
    """Return `period, scenario, bus, bus_carrier, bucket, a, b` of the asked buses."""
    reader = ctx.reader
    query = ctx.query
    where = _carrier_where(query.filters.bus_carrier)
    buses = f"SELECT bid FROM {ctx.buses}{where}"  # noqa: S608
    # Refuses a step or window the axis cannot take, before anything is built.
    bucketed = bucketed_weightings(
        ctx, query.step, query.window, reader.tables.snapshots()
    )
    weights = f"SELECT sid, period, bucket, objective FROM ({bucketed})"  # noqa: S608
    load = query.weighting == "load"

    found = None
    if load and ctx.shared_ports and not window_is_set(query.window):
        if query.step is None:
            table = bus_price_sums(reader)
            if table is not None:
                found = f"SELECT *, 0 AS bucket FROM {table} WHERE bid IN ({buses})"  # noqa: S608
        else:
            table = bus_withdrawal(reader)
            if table is not None:
                connected = _connected(reader.tables.ports())
                found = _price_sums(reader, weights, buses, (table, connected))
    if found is None:
        withdrawals = _scanned_withdrawals(ctx, buses) if load else None
        found = _price_sums(reader, weights, buses, withdrawals)
    return (
        "SELECT s.period, s.scenario, b.name AS bus, b.carrier AS bus_carrier, "  # noqa: S608
        f"s.bucket, s.a, s.b FROM ({found}) s JOIN {ctx.buses} b ON b.bid = s.bid"
    )


def _per_bus_columns(ctx: Computation) -> list[str]:
    meta = ctx.reader.meta
    return [
        *(["period"] if meta.multi_period else []),
        *(["scenario"] if meta.stochastic else []),
    ]


def _step_column(ctx: Computation) -> str | None:
    return None if ctx.query.step is None else "step"


def _series(ctx: Computation) -> pd.DataFrame:
    """Every bus's raw price per snapshot (`groupby_time="none"`)."""
    spine = _priced_spine(ctx)
    lead = ", ".join(_per_bus_columns(ctx))
    return ctx.reader.query(
        f"SELECT {lead + ', ' if lead else ''}bus AS name, snapshot, "  # noqa: S608
        f"price AS value FROM ({spine}) ORDER BY ALL"
    )


def _mean_relation(spine: str, column: str, *, step: bool = False) -> str:
    """Per-bus `column` (`a` or `b`) as a values relation for `group_sql`.

    A bus has no asset carrier: pypsa's `carrier` Bus column is the bus carrier.
    """
    return (
        "SELECT NULL::VARCHAR AS component, scenario, period, bus AS name, "  # noqa: S608
        "bus, bus_carrier, bus_carrier AS carrier, "
        f"{'bucket AS step, ' if step else ''}{column} AS value FROM ({spine})"
    )


def prices(ctx: Computation) -> pd.DataFrame:
    """Objective- and load-weighted bus prices, per period (and scenario).

    A `step` buckets the numerator `sum(objective * w * price)` and the
    denominator `sum(objective * w)` per bus, then divides them per bucket, the
    rule the other composite metrics follow. A `window` drops snapshots first.
    """
    query = ctx.query
    if query.groupby_time == "none":
        return _series(ctx)

    per_bus = _per_bus(ctx)
    lead = _per_bus_columns(ctx)
    step = _step_column(ctx)
    if ctx.groupby is None:
        select = ", ".join(
            [
                *lead,
                "bus AS name",
                *(["bucket AS step"] if step else []),
                "a / b AS value",
            ]
        )
        return ctx.reader.query(f"SELECT {select} FROM ({per_bus}) ORDER BY ALL")  # noqa: S608
    # Both the numerator and the denominator read it, so it is computed once.
    ctx.reader.query(f"CREATE OR REPLACE TEMP TABLE {_STAT_PRICE_SUMS} AS {per_bus}")
    per_bus = f"SELECT * FROM {_STAT_PRICE_SUMS}"  # noqa: S608
    relation = {c: _mean_relation(per_bus, c, step=step is not None) for c in "ab"}
    numerator = ctx.reader.query(group_sql(ctx, relation["a"], step))
    denominator = ctx.reader.query(group_sql(ctx, relation["b"], step))
    keys = [c for c in dimension_columns(ctx, step) if c != "component"]
    both = numerator.drop(columns="component").merge(
        denominator.drop(columns="component"), on=keys, suffixes=("_a", "_b")
    )
    return both[keys].assign(value=both["value_a"] / both["value_b"])


def prices_unit(_ctx: Computation) -> str:
    """PyPSA labels a price per MWh."""
    return "currency / MWh"
