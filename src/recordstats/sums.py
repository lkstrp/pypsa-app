"""Series read once: the sums an opened record keeps, and one scan.

Both read a record attribute's own frame (`RecordViews.series_view`) and match
its rows to ports on numbers, so one scan serves every component and port of
the attribute and the labels are joined after the rows shrink. An attribute
without a port is the asset's, filed under `aid`.

`port_sums` keeps the time reduction of the whole axis per port. It holds the
series times a snapshot weight, before any sign, as `net` and the magnitudes
`pos` and `neg` of its two signs, so a caller applies the port's sign and its
clip to the sums. A query with a step or a window reads `scan` instead.

`group_series` keeps the snapshot axis and reduces the ports: the signed power of
the active ports of each `gid` per snapshot. It answers a step or an unreduced
axis for a query that tells no two ports of a `gid` apart.

`product_sums` keeps, per port, the whole-axis sum of a product of series a
metric multiplies snapshot by snapshot.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from recordstats.aggregate import exact_sum, fine_sum, window_is_set, window_sql
from recordstats.assets import ONE_PORT_COMPONENTS, lit, same_key
from recordstats.errors import RecordReadError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

    from duckdb import DuckDBPyConnection

    from recordstats.aggregate import Weighting
    from recordstats.assets import Computation
    from recordstats.reader import RecordReader

logger = logging.getLogger(__name__)

__all__ = [
    "Members",
    "answers",
    "asset_series",
    "build_sums",
    "dispatch_members",
    "dispatch_variable",
    "group_series",
    "matched",
    "port_members",
    "port_sums",
    "product_sums",
    "restriction",
    "scan",
]

# Record attribute to the `(component, port)` read from it, a port `None` standing
# for every one of the type.
Members = dict[str, list[tuple[str, int | None]]]

# `exact_sum`'s fine scale and the magnitude it holds, for the one-pass build.
_BITS = 60
_LIMIT = 2.0**44
# The finer scale of a group whose magnitudes all stay under 1, such as solver noise.
_QUIET_BITS = 92
# pid, period and three sums.
_ROW_BYTES = 40
# gid, sid and three sums, with DuckDB's own overhead.
_GROUP_ROW_BYTES = 48
# pid, period and at most three sums.
_PRODUCT_ROW_BYTES = 40
_WEIGHTINGS = ("objective", "generators", "stores")


def dispatch_variable(c: str, port: int) -> str:
    """Return the output attribute holding component `c`'s dispatch at `port`."""
    return "p" if c in ONE_PORT_COMPONENTS else f"p{port}"


def dispatch_members(reader: RecordReader, ports: Iterable[tuple[str, int]]) -> Members:
    """Return the dispatch of `ports`, `(component, port)`, by record attribute."""
    members: Members = {}
    for c, port in ports:
        address = reader.views.series_address(c, dispatch_variable(c, port))
        if address is not None:
            members.setdefault(address[0], []).append((c, port))
    return members


def port_members(reader: RecordReader, ports: str) -> Members:
    """Return the dispatch of the rows `ports`, by record attribute."""
    found = reader.query(
        f"SELECT DISTINCT component, port_index FROM {ports} ORDER BY ALL"  # noqa: S608
    )
    held = zip(found["component"], found["port_index"].astype(int), strict=True)
    return dispatch_members(reader, held)


def restriction(ports: Sequence[tuple[str, int | None]]) -> str:
    """Restrict the port rows `p` to `ports`."""
    return " OR ".join(
        f"p.component = {lit(c)}"
        if port is None
        else f"(p.component = {lit(c)} AND p.port_index = {port})"
        for c, port in ports
    )


def answers(ctx: Computation) -> bool:
    """Whether the kept sums hold the query's time reduction, a `sum` or `mean`."""
    query = ctx.query
    return (
        query.groupby_time != "none"
        and query.step is None
        and not window_is_set(query.window)
    )


def port_sums(
    reader: RecordReader, record_attribute: str, weighting: Weighting
) -> str | None:
    """Return the table `pid, period, net, pos, neg` of `record_attribute`.

    `pid` is the port in `RecordTables.ports`, which the caller has built.
    `None` when the table is over the limit.
    """
    ports = reader.tables.ports()
    column = _shared_weighting(reader, weighting)
    periods = max(1, len(reader.meta.periods))
    rows = int(reader.query(f"SELECT count(*) AS n FROM {ports}")["n"].iloc[0])  # noqa: S608

    def build(cursor: DuckDBPyConnection, table: str) -> None:
        weight = "1.0" if column == "unit" else f"t.{column}"
        values = matched(
            reader,
            record_attribute,
            ports,
            f"m.pid AS pid, t.period AS period, s.value AS v, {weight} AS w",
        )
        build_sums(cursor, table, "pid, period", values)

    return reader.tables.kept(
        f"sums_{record_attribute}_{column}", rows * periods, _ROW_BYTES, build
    )


def group_series(reader: RecordReader) -> str | None:
    """Return the table `gid, sid, net, pos, neg` of the active ports' dispatch.

    `gid` and `sid` are those of `RecordTables.ports`, which the caller has
    built, and `RecordTables.snapshots`. The sums are of `sign * p<port>`: `pos`
    and `neg` are the magnitudes of its two signs. A snapshot a group has no
    row in is absent. `None` when the table is over the limit, or the series
    holds a non-finite value, which drops its port from a sum.
    """
    ports = reader.tables.ports()
    snapshots = reader.tables.snapshots()
    rows = reader.query(
        f"SELECT (SELECT count(DISTINCT gid) FROM {ports} WHERE active) "  # noqa: S608
        f"* (SELECT count(*) FROM {snapshots}) AS n"
    )

    def build(cursor: DuckDBPyConnection, table: str) -> None:
        active = f"(SELECT * FROM {ports} WHERE active)"  # noqa: S608
        selects = [
            matched(
                reader,
                record,
                f"(SELECT * FROM {ports} p WHERE active AND "  # noqa: S608
                f"({restriction(members)}))",
                "m.gid AS gid, t.sid AS sid, m.sign * s.value AS v, 1.0 AS w",
                carried=("gid", "sign"),
            )
            for record, members in port_members(reader, active).items()
        ]
        values = " UNION ALL ".join(selects) or (
            "SELECT NULL::BIGINT AS gid, NULL::BIGINT AS sid, "
            "NULL::DOUBLE AS v, 1.0 AS w WHERE FALSE"
        )
        if not build_sums(cursor, table, "gid, sid", values):
            return
        finite = " AND ".join(f"isfinite({c})" for c in ("net", "pos", "neg"))
        found_wild = cursor.execute(
            f"SELECT bool_or(NOT ({finite})) FROM {table}"  # noqa: S608
        ).fetchone()
        if found_wild is not None and found_wild[0]:
            # One row without a group records the answer, so it is found once.
            cursor.execute(
                f"CREATE OR REPLACE TABLE {table} AS SELECT NULL::BIGINT AS gid, "
                "NULL::BIGINT AS sid, NULL::DOUBLE AS net, NULL::DOUBLE AS pos, "
                "NULL::DOUBLE AS neg"
            )

    table = reader.tables.kept(
        "group_series", int(rows["n"].iloc[0]), _GROUP_ROW_BYTES, build
    )
    if table is None:
        return None
    unusable = reader.query(f"SELECT count(*) AS n FROM {table} WHERE gid IS NULL")  # noqa: S608
    return None if int(unusable["n"].iloc[0]) else table


def product_sums(
    reader: RecordReader,
    name: str,
    sql: Callable[[], str],
    *,
    total: Callable[[str], str] = exact_sum,
) -> str | None:
    """Return the table `pid, period` and the sums of `sql`'s value columns.

    `sql` returns the select of a per-snapshot product over the ports of
    `RecordTables.ports`, `pid`, `period` and the values, and may read shared
    tables only. `None` when the table is over the limit or some file it reads
    cannot be read. `total` is the aggregate of a value column.
    """
    try:
        ports = reader.tables.ports()
        periods = max(1, len(reader.meta.periods))
        count = reader.query(f"SELECT count(*) AS n FROM {ports}")  # noqa: S608

        def build(cursor: DuckDBPyConnection, table: str) -> None:
            select = sql()
            columns = cursor.execute(f"DESCRIBE {select}").fetchall()
            sums = ", ".join(
                f"{total(column)} AS {column}"
                for column, *_ in columns
                if column not in ("pid", "period")
            )
            cursor.execute(
                f"CREATE TABLE {table} AS SELECT pid, period, {sums} "  # noqa: S608
                f"FROM ({select}) GROUP BY pid, period"
            )

        return reader.tables.kept(
            f"product_{name}",
            int(count["n"].iloc[0]) * periods,
            _PRODUCT_ROW_BYTES,
            build,
        )
    except RecordReadError:
        logger.warning("product_%s is not kept, scanning instead", name, exc_info=True)
        return None


def asset_series(
    reader: RecordReader, view: str, assets: str, *, on_bus: bool = False
) -> str:
    """Return `aid, sid, value` of the per-snapshot rows of the long view `view`.

    `assets` selects `aid, name, scenario` (and `bus` under `on_bus`), each
    asset once. A row without a scenario counts for every scenario.
    """
    scenario = (
        "(c.scenario IS NULL OR c.scenario IS NOT DISTINCT FROM a.scenario)"
        if reader.meta.stochastic
        else "TRUE"
    )
    bus = " AND c.bus = a.bus" if on_bus else ""
    period = same_key("c.period", "t.period", varies=reader.meta.multi_period)
    return (
        f'SELECT a.aid AS aid, t.sid AS sid, c.value AS value FROM "{view}" c '  # noqa: S608
        f"JOIN ({assets}) a ON a.name = c.name AND {scenario}{bus} "
        f"JOIN {reader.tables.snapshots()} t ON t.snapshot = c.snapshot AND {period}"
    )


def scan(ctx: Computation, record_attribute: str, *, asset: bool = False) -> str:
    """Return `pid, sid, value` of `record_attribute`'s rows inside the window.

    The ports are those of `stat_ports`, each once. `asset` reads the series of
    each asset instead, its port 0 or none, filed under `aid` whatever ports the
    query holds.
    """
    return matched(
        ctx.reader,
        record_attribute,
        ctx.ports,
        "m.pid AS pid, t.sid AS sid, s.value AS value",
        window=window_sql(ctx, ctx.query.window),
        asset=asset,
    )


def matched(  # noqa: PLR0913
    reader: RecordReader,
    record_attribute: str,
    ports: str,
    select: str,
    *,
    window: str = "",
    asset: bool = False,
    carried: tuple[str, ...] = (),
    given: str = "",
) -> str:
    """Select from the series `s` joined to its port `m` and its snapshot `t`.

    `ports` are rows of `stat_ports` or `RecordTables.ports`, and `window` a
    `WHERE` clause over the snapshots. `carried` names the columns of `ports`
    that `m` has besides `pid`. `given` is the `WITH` clause `ports` reads, which
    the caller puts before the returned select.
    """
    entries = _asked(
        reader,
        ports,
        reader.views.series_ports(record_attribute),
        asset=asset,
        given=given,
    )
    owners = _owners(
        ports,
        entries,
        stochastic=reader.meta.stochastic,
        asset=asset,
        carried=carried,
    )
    series = reader.views.series_view(record_attribute)
    snapshots = reader.tables.snapshots()
    scenario = same_key("m.scenario", "s.scenario", varies=reader.meta.stochastic)
    period = same_key("s.period", "t.period", varies=reader.meta.multi_period)
    return (
        f'SELECT {select} FROM "{series}" s JOIN ({owners}) m '  # noqa: S608
        f"ON m.name = s.name AND m.port IS NOT DISTINCT FROM s.port AND {scenario} "
        f"JOIN (SELECT * FROM {snapshots}{window}) t "
        f"ON t.snapshot = s.snapshot AND {period}{_on_ports(entries)}"
    )


def _asked(
    reader: RecordReader,
    ports: str,
    entries: Sequence[tuple[str, int | None]],
    *,
    asset: bool,
    given: str,
) -> list[tuple[str, int | None]]:
    """Return the `entries` some port of `ports` reads."""
    found = reader.query(
        f"{given} SELECT DISTINCT component, port_index FROM {ports}"  # noqa: S608
    )
    held = set(zip(found["component"], found["port_index"].astype(int), strict=True))
    if asset:
        types = {c for c, _ in held}
        return [(c, port) for c, port in entries if c in types and port in (None, 0)]
    return [(c, port) for c, port in entries if (c, port or 0) in held]


def _on_ports(entries: Sequence[tuple[str, int | None]]) -> str:
    """Restrict the series to the ports of `entries`.

    The join matches them already, but only a constant filter reaches the file scan.
    """
    if not entries:
        return ""
    numbers = sorted({port for _, port in entries if port is not None})
    terms = []
    if numbers and numbers[-1] - numbers[0] == len(numbers) - 1:
        # DuckDB joins a longer `IN` list, which costs a tenth of a whole scan.
        terms.append(f"s.port BETWEEN {numbers[0]} AND {numbers[-1]}")
    elif numbers:
        terms.append(f"s.port IN ({', '.join(map(str, numbers))})")
    if any(port is None for _, port in entries):
        terms.append("s.port IS NULL")
    return f" WHERE {' OR '.join(terms)}"


def _owners(
    ports: str,
    entries: Sequence[tuple[str, int | None]],
    *,
    stochastic: bool,
    asset: bool,
    carried: tuple[str, ...],
) -> str:
    """Return `name, port, scenario, pid`: the port each series row belongs to.

    `entries` are the `(component, port)` holding the attribute, the port `None`
    for one without. A series row without a scenario counts for every scenario,
    so each port has a second row with a NULL one. An `OR` in the join would
    keep DuckDB from hashing it.
    """
    if not entries:
        more = "".join(f", NULL AS {column}" for column in carried)
        return (
            "SELECT NULL::VARCHAR AS name, NULL::BIGINT AS port, "
            f"NULL::VARCHAR AS scenario, NULL::BIGINT AS pid{more} WHERE FALSE"
        )
    values = ", ".join(
        f"({lit(c)}, {port or 0}, {'NULL' if port is None else port}::BIGINT)"
        for c, port in entries
    )
    pid = "p.aid" if asset else "CASE WHEN r.port IS NULL THEN p.aid ELSE p.pid END"
    on_port = "" if asset else " AND r.k = p.port_index"
    more = "".join(f", p.{column}" for column in carried)
    owners = (
        f"SELECT DISTINCT p.name, r.port, p.scenario, {pid} AS pid{more} "  # noqa: S608
        f"FROM {ports} p "
        f"JOIN (VALUES {values}) r(c, k, port) ON r.c = p.component{on_port}"
    )
    if not stochastic:
        return owners
    return (
        f"WITH o AS ({owners}) SELECT * FROM o UNION ALL "  # noqa: S608
        "SELECT * REPLACE (NULL::VARCHAR AS scenario) FROM o"
    )


def _shared_weighting(reader: RecordReader, weighting: Weighting) -> str:
    """Return the first snapshot weighting equal to `weighting` in every snapshot."""
    if weighting == "unit":
        return weighting
    same = ", ".join(
        f"bool_and({other} IS NOT DISTINCT FROM {weighting}) AS {other}"
        for other in _WEIGHTINGS
    )
    found = reader.query(f"SELECT {same} FROM {reader.tables.snapshots()}")  # noqa: S608
    return next((w for w in _WEIGHTINGS if bool(found[w].iloc[0])), weighting)


def build_sums(cursor: DuckDBPyConnection, table: str, keys: str, values: str) -> bool:
    """Create `table` from `values`, the rows of `keys`, `v` and `w`.

    One pass scales each product to an integer and derives all three sums from
    it. A group of small values only is summed on a finer grid, as the ratio of
    two sums may be read (`fine_sum`). Only a value the pass cannot hold, a
    non-finite one among them, rebuilds the table with `fine_sum`, about twice as
    slow. Returns whether it did.
    """
    scale, quiet = repr(2.0**_BITS), repr(2.0**_QUIET_BITS)

    def either(loud: str, small: str) -> str:
        return (
            f"CASE WHEN largest < 1.0 THEN CAST({small} AS DOUBLE) / {quiet} "
            f"ELSE CAST({loud} AS DOUBLE) / {scale} END"
        )

    cursor.execute(
        f"CREATE TABLE {table} AS SELECT {keys}, "  # noqa: S608
        f"{either('net', 'small_net')} AS net, {either('pos', 'small_pos')} AS pos, "
        f"{either('pos - COALESCE(net, 0)', 'small_pos - small_net')} AS neg, wild "
        f"FROM (SELECT {keys}, SUM(q) AS net, "
        "SUM(CASE WHEN v > 0 THEN q ELSE 0 END) AS pos, "
        "SUM(small) AS small_net, "
        "SUM(CASE WHEN v > 0 THEN small ELSE 0 END) AS small_pos, "
        "max(abs(x)) AS largest, "
        "bool_or(x IS NOT NULL AND q IS NULL) AS wild FROM ("
        f"SELECT {keys}, v, x, CASE WHEN abs(x) < {_LIMIT!r} "
        f"THEN CAST(x * {scale} AS HUGEINT) END AS q, "
        f"CASE WHEN abs(x) < 1.0 THEN CAST(x * {quiet} AS HUGEINT) END AS small "
        f"FROM (SELECT *, v * w AS x FROM ({values}))) GROUP BY {keys})"
    )
    found = cursor.execute(f"SELECT bool_or(wild) FROM {table}").fetchone()  # noqa: S608
    if found is None or not found[0]:
        cursor.execute(f"ALTER TABLE {table} DROP COLUMN wild")
        return False
    cursor.execute(
        f"CREATE OR REPLACE TABLE {table} AS SELECT {keys}, "  # noqa: S608
        f"{fine_sum('v * w')} AS net, {fine_sum('greatest(v, 0.0) * w')} AS pos, "
        f"{fine_sum('greatest(-v, 0.0) * w')} AS neg "
        f"FROM ({values}) GROUP BY {keys}"
    )
    return True
