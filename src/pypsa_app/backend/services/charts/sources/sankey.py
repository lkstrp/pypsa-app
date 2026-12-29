"""The `sankey` source: a network's energy balance as flows between carriers.

A member named like a bus carrier gets a node of its own (`<X> supply`, `<X>
load`, `<X> net discharge`, `<X> net charge`, `<X> losses`, `<X> conversion`)
so no flow loops onto its own node or merges with another bus; a member with
no carrier counts as its bus carrier's own. Small flows pool into one `<X>
other supply` / `<X> other use` node per bus carrier (`_pool_small`), the
rows run sector by sector, and a one-to-one chain (a supply and its bus, a bus
and its only load) is drawn as one node (`merge_chains`), so a sector network
needs about half the columns and its names room to be read.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Literal

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import (
    ChartLint,
    ChartPayload,
    SankeyChart,
    SankeyData,
    SankeyLink,
    SankeyNode,
)
from pypsa_app.backend.services.charts.aggregate import UNASSIGNED, pair_frame
from pypsa_app.backend.services.charts.bound import Bound
from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.services.charts.display_names import display_name
from pypsa_app.backend.services.charts.limits import (
    MAX_SANKEY_EDGES,
    MAX_SANKEY_NODES,
    require_within_row_limit,
)
from pypsa_app.backend.services.charts.lint import sankey_lint
from pypsa_app.backend.services.charts.notes import carrier_ref
from pypsa_app.backend.services.charts.quantity import format_quantity
from pypsa_app.backend.services.charts.sectors import SECTORS, sector_of
from pypsa_app.backend.services.charts.titles import default_title
from pypsa_app.backend.utils.text import cut
from recordstats import COMPONENTS, is_mass_unit, open_record

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path


_STORAGE = ("Store", "StorageUnit")
_LINK = ("Link", "Process")
_PASSIVE = ("Line", "Transformer")
# One query each, so a generator and a load sharing a name keep their signs.
_REST = tuple(c for c in COMPONENTS if c not in {*_STORAGE, *_LINK, *_PASSIVE})
# Relative floor under which a value is float noise, not a flow.
_NOISE = 1e-9
# Unspecified units keep the conventional PyPSA energy basis. Electrical, thermal
# and fuel (heating value) MWh are on the same scale; explicit prefixes must be
# converted.
_MWH_SCALE = {"": 1e-6, "k": 1e-3, "M": 1.0, "G": 1e3, "T": 1e6, "P": 1e9}
_ENERGY = re.compile(r"([kMGTP]?)Wh(?:_(?:el|th|LHV|HHV))?")
# How many folded-away bus carriers a note names before counting the rest.
_LISTED = 6
# Longest carrier name or unit those notes quote.
_NAME_CHARS = 60

Row = tuple[str, str, float]
NodeKey = tuple[Literal["carrier", "bus_carrier"], str]


@dataclass(frozen=True)
class Edge:
    """A flow from `source` to `target`, coloured by `carrier`."""

    source: str
    target: str
    value: float
    carrier: str


def find_cycle(
    edges: Iterable[Edge], done: set[str] | None = None
) -> list[Edge] | None:
    """One directed cycle of `edges`, None when they form a DAG.

    Nodes in `done` are known acyclic and are skipped, the ones finished here are added.
    """
    out: dict[str, list[Edge]] = {}
    for edge in edges:
        out.setdefault(edge.source, []).append(edge)
    finished: set[str] = done if done is not None else set()
    for root in list(out):
        if root in finished:
            continue
        position = {root: 0}
        path: list[Edge] = []
        stack = [(root, iter(out.get(root, [])))]
        while stack:
            node, children = stack[-1]
            for edge in children:
                nxt = edge.target
                if nxt in position:
                    return [*path[position[nxt] :], edge]
                if nxt not in finished:
                    path.append(edge)
                    position[nxt] = len(stack)
                    stack.append((nxt, iter(out.get(nxt, []))))
                    break
            else:
                stack.pop()
                del position[node]
                finished.add(node)
                if path:
                    path.pop()
    return None


def _tied(value: float) -> float:
    """`value` to nine significant digits, so solver noise never orders edges."""
    return float(f"{value:.9g}")


def break_cycles(
    edges: list[Edge],
    unit: str | None = None,
    bus_carriers: frozenset[str] = frozenset(),
) -> tuple[list[Edge], list[Edge], list[str]]:
    """`edges` split into the kept DAG, the cut edges, and a note per loop.

    Each loop is cut at its weakest edge; the cut keeps its real target so the
    client draws it as a return pipe. Cuts sharing `(source, target, carrier)`
    merge by adding their values. Values equal to nine significant digits tie
    and ties go to the edge names, so float noise below that does not decide;
    the links and returns sort the same way. Nodes in `bus_carriers` are named
    as bus carriers in the notes, the others as carriers (tokens the client labels).
    """
    kept: dict[Edge, int] = {}
    for edge in edges:
        kept[edge] = kept.get(edge, 0) + 1
    finished: set[str] = set()

    def shown(node: str) -> str:
        return carrier_ref(node, "bus_carrier" if node in bus_carriers else "carrier")

    returns: list[Edge] = []
    twins: dict[tuple[str, str, str], int] = {}
    notes: list[str] = []
    while (cycle := find_cycle(kept, finished)) is not None:
        weakest = min(cycle, key=lambda e: (_tied(e.value), e.source, e.target))
        if kept[weakest] > 1:
            kept[weakest] -= 1
        else:
            del kept[weakest]
        key = (weakest.source, weakest.target, weakest.carrier)
        twin = twins.get(key)
        if twin is None:
            twins[key] = len(returns)
            returns.append(weakest)
        else:
            returns[twin] = Edge(*key[:2], returns[twin].value + weakest.value, key[2])
        notes.append(
            f"loop broken at {shown(weakest.source)} -> "
            f"{shown(weakest.target)} "
            f"({format_quantity(weakest.value, unit)}), "
            "drawn as a return pipe below the diagram"
        )
    return [e for e, count in kept.items() for _ in range(count)], returns, notes


def sankey_data(
    edges: list[Edge],
    node_keys: dict[str, NodeKey],
    unit: str | None = None,
    members: dict[str, list[str]] | None = None,
) -> tuple[SankeyData, list[str]]:
    """Return the sankey over `edges`, with the notes for the loops it broke.

    `node_keys` gives each node's `(dimension, id)`; a node named apart from
    its carrier (`gas supply`) keeps the raw id. Nodes sit in the order they
    first appear in the kept edges, then the returns; links and returns run by
    descending value. `members` lists the nodes a merged node took in.
    """
    members = members or {}
    bus_carriers = frozenset(
        n for n, (dim, _) in node_keys.items() if dim == "bus_carrier"
    )
    kept, returns, notes = break_cycles(edges, unit, bus_carriers)
    names: list[str] = []
    seen: set[str] = set()
    for edge in [*kept, *returns]:
        for name in (edge.source, edge.target):
            if name not in seen:
                seen.add(name)
                names.append(name)
    nodes = [
        SankeyNode(
            name=name,
            dimension=node_keys[name][0],
            id=node_keys[name][1],
            members=members.get(name, []),
        )
        for name in names
    ]

    def wire(group: list[Edge]) -> list[SankeyLink]:
        return [
            SankeyLink(
                source=e.source, target=e.target, value=e.value, carrier=e.carrier
            )
            for e in sorted(group, key=lambda e: (-_tied(e.value), e.source, e.target))
        ]

    return SankeyData(nodes=nodes, links=wire(kept), returns=wire(returns)), notes


def _require_within_caps(edges: list[Edge]) -> None:
    """Raise `UnprocessableError` when `edges` has too many nodes or edges to draw."""
    nodes = {name for e in edges for name in (e.source, e.target)}
    for what, count, limit in (
        ("nodes", len(nodes), MAX_SANKEY_NODES),
        ("edges", len(edges), MAX_SANKEY_EDGES),
    ):
        if count > limit:
            msg = (
                f"the sankey has {count} {what}, above the {limit} limit; "
                "raise the threshold or narrow the filter"
            )
            raise UnprocessableError(msg)


def _bus_metadata(record: Path) -> dict[str, tuple[str, str]]:
    """Bus name to carrier and unit, preserving the unit of each individual bus."""
    with open_record(record) as reader:
        if "Bus" not in reader.components:
            return {}
        columns = [c for c in ("carrier", "unit") if c in reader.static_columns("Bus")]
        buses = reader.static("Bus", columns).reindex(
            columns=["name", "carrier", "unit"]
        )
    return {
        str(bus): (
            carrier if isinstance(carrier, str) and carrier else UNASSIGNED,
            unit.strip() if isinstance(unit, str) else "",
        )
        for bus, carrier, unit in buses.itertuples(index=False, name=None)
    }


def _energy_basis(unit: str) -> tuple[float, str]:
    """Return a multiplier and the resulting unit; unknown units keep their own basis.

    Treat labels containing spaces, such as `land transport`, as unspecified
    units and use the default MWh basis.
    """
    if not unit or any(c.isspace() for c in unit):
        return 1.0, "MWh"
    match = _ENERGY.fullmatch(unit)
    return (_MWH_SCALE[match[1]], "MWh") if match else (1.0, unit)


def _balance_rows(
    definition: SankeyChart, bound: Bound
) -> tuple[
    list[tuple[str, str, str, float]],
    str | None,
    dict[str, str],
    set[str],
    dict[str, set[str]],
]:
    """Return the balance rows, their common unit and the carriers left out or touched.

    That is the mass carriers left out, every energy bus carrier and the bus carriers
    each link carrier touches, the last two taken before the focus filter.
    """
    records = list(bound.locals.values())
    buses = _bus_metadata(records[0])
    mass = {carrier: unit for carrier, unit in buses.values() if is_mass_unit(unit)}
    focus = definition.query.bus_carrier
    units: set[str] = set()
    bus_carriers: set[str] = set()
    link_buses: dict[str, set[str]] = {}
    rows: list[tuple[str, str, str, float]] = []
    for kind, components in (
        ("storage", _STORAGE),
        ("link", _LINK),
        ("passive", _PASSIVE),
        *(("rest", (c,)) for c in _REST),
    ):
        frame, _ = pair_frame(
            "energy_balance",
            ("carrier", "bus"),
            records,
            list(bound.locals),
            window=definition.query.window,
            time_sum=True,
            components=components,
            allow_empty=True,
            limit_rows=False,
        )
        totals: dict[tuple[str, str], float] = defaultdict(float)
        for carrier, bus, value in frame.itertuples(index=False, name=None):
            bus_carrier, bus_unit = buses[bus]
            if is_mass_unit(bus_unit):
                continue
            bus_carriers.add(bus_carrier)
            if kind == "link":
                link_buses.setdefault(carrier, set()).add(bus_carrier)
            if focus is not None and bus_carrier != focus:
                continue
            factor, unit = _energy_basis(bus_unit)
            if value:
                units.add(unit)
            totals[carrier, bus_carrier] += float(value) * factor
        require_within_row_limit(len(rows) + len(totals))
        rows.extend((kind, *key, value) for key, value in totals.items())
    common_unit = next(iter(units)) if len(units) == 1 else None
    return rows, common_unit, mass, bus_carriers, link_buses


def _sort_rows(rows: list[tuple[str, str, str, float]]) -> None:
    """Sort `rows` in place by their bus carrier's sector.

    Then the bus carriers go by throughput, then the flows by size, largest first,
    names breaking ties. Nodes sit in first-appearance order and ECharts relaxes
    from there, so the drawing groups by sector and every column starts with
    its biggest flows at the top.
    """
    throughput: dict[str, float] = {}
    for _kind, _carrier, bus_carrier, value in rows:
        throughput[bus_carrier] = throughput.get(bus_carrier, 0.0) + abs(value)

    def rank(bus_carrier: str) -> int:
        sector = sector_of(bus_carrier)
        return SECTORS.index(sector) if sector in SECTORS else len(SECTORS)

    rows.sort(key=lambda r: (rank(r[2]), -throughput[r[2]], r[2], -abs(r[3]), r[1]))


def _own_flows(rows: list[tuple[str, str, str, float]]) -> int:
    """Rewrite, in place, the rows of carrier-less members, and count them.

    They become their bus carrier's own (drawn as `<X> supply` or `<X> load`).

    pypsa leaves a Load's carrier empty by default, so on many records the
    whole demand would otherwise be one node named `unassigned`. A link with
    no carrier is left alone: it is a conversion whose name is missing.
    """
    count = 0
    for i, (kind, carrier, bus_carrier, value) in enumerate(rows):
        if carrier == UNASSIGNED and kind != "link" and bus_carrier != UNASSIGNED:
            rows[i] = (kind, bus_carrier, bus_carrier, value)
            count += 1
    return count


def _edges(
    rows: list[tuple[str, str, str, float]],
    bus_carriers: set[str] | None = None,
    link_buses: dict[str, set[str]] | None = None,
) -> tuple[list[Edge], dict[str, str], int, tuple[int, float]]:
    """Return edges from `(kind, carrier, bus_carrier, value)` rows, with their counts.

    Also returned are the raw carrier behind each renamed node, the count of bus-own
    link ports, and the count and total of the rows dropped under the noise floor.

    A load or generator named like any of `bus_carriers` (default: those in
    `rows`) gets its own node, so a load carrier `electricity` never merges
    with an `electricity` bus elsewhere. A link named like another bus carrier
    does merge, on purpose: that is the pass-through (`gas` -> `gas for
    industry` link -> `gas for industry` bus). A link named like the bus it
    draws from and feeding another (a `biomass` plant on the `biomass` bus) is
    a conversion: it gets a `<X> conversion` node, so the bus keeps its
    balance and the plant shows its loss. A link whose ports all sit on its
    namesake bus carrier is the bus itself (DC links on DC buses), not drawn.
    `link_buses` (default: from `rows`) names each link carrier's bus
    carriers, so a focused chart still tells a conversion from the bus.
    """
    edges: list[Edge] = []
    raw: dict[str, str] = {}
    own_ports = 0
    noise_count, noise_total = 0, 0.0
    floor = _NOISE * sum(abs(v) for *_, v in rows)
    buses = bus_carriers if bus_carriers is not None else {b for _, _, b, _ in rows}
    if link_buses is None:
        link_buses = {}
        for kind, carrier, bus_carrier, _value in rows:
            if kind == "link":
                link_buses.setdefault(carrier, set()).add(bus_carrier)
    converters = {
        carrier
        for kind, carrier, bus_carrier, value in rows
        if kind == "link"
        and carrier == bus_carrier
        and value < 0
        and len(link_buses[carrier]) > 1
    }
    for kind, carrier, bus_carrier, value in rows:
        if abs(value) <= floor:
            noise_count += 1
            noise_total += abs(value)
            continue
        node = carrier
        if kind == "storage":
            node = f"{carrier} net {'discharge' if value > 0 else 'charge'}"
        elif kind == "passive" and value < 0:
            node = f"{carrier} {'net ' if carrier != bus_carrier else ''}losses"
        elif kind == "link" and carrier in converters:
            node = f"{carrier} conversion"
        elif carrier == bus_carrier and kind == "link":
            own_ports += 1
            continue
        elif carrier == bus_carrier or (kind == "rest" and carrier in buses):
            node = f"{carrier} {'supply' if value > 0 else 'load'}"
        if node != carrier:
            raw[node] = carrier
        source, target = (node, bus_carrier) if value > 0 else (bus_carrier, node)
        edges.append(Edge(source, target, abs(value), carrier))
    return edges, raw, own_ports, (noise_count, noise_total)


@dataclass(frozen=True)
class Pooling:
    """What `_pool_small` did to the edges."""

    edges: list[Edge]
    # flows folded into an `other` node that is drawn, and their total
    pooled: int
    pooled_total: float
    # flows whose pool stayed under the threshold itself, or sat on a minor
    # bus carrier, left out; and their total
    left_out: int
    left_out_total: float
    # bus carriers under the threshold of the largest, folded away entirely
    minor: tuple[str, ...]


# `_pool_small`'s verdict on an edge that leaves the drawing without a pool.
_DROP = ("", False)


def _across(
    edges: list[Edge], buses: dict[str, float], minor: set[str]
) -> tuple[dict[tuple[str, bool], set[str]], dict[tuple[str, bool], int]]:
    """Return the bus carriers on each side of every non-bus node, and the major count.

    This is per non-bus node and side (`True` for what it sends to), so `_pool_small`
    sees across a converter in its flow direction.
    """
    across: dict[tuple[str, bool], set[str]] = {}
    for e in edges:
        if e.source in buses and e.target not in buses:
            across.setdefault((e.target, False), set()).add(e.source)
        elif e.target in buses and e.source not in buses:
            across.setdefault((e.source, True), set()).add(e.target)
    return across, {k: len(v - minor) for k, v in across.items()}


def _pool_small(
    edges: list[Edge], bus_carriers: set[str], threshold: float, raw: dict[str, str]
) -> Pooling:
    """Return `edges` with the small flows folded into pooled edges.

    There is one `<X> other supply` or `<X> other use` edge per bus carrier and side.

    A bus carrier whose throughput is under `threshold` of the largest one is
    minor: its own flows leave the drawing, and what reaches it from a major
    bus carrier pools on that side, so a home battery or a water tank draws no
    chain of its own. On a major bus carrier a flow under `threshold` of its
    throughput pools on its side; a pool that stays under the threshold itself
    is left out rather than drawn as a sliver. The share is the bus carrier's
    own, not the network's: on a sector network one per cent of everything is
    more than most of a bus carrier's suppliers. A flow between two major bus
    carriers is kept: it belongs to both balances, also through a converter
    node between them. A converter port on a major bus carrier pools when
    the converter otherwise reaches only minor ones. `raw` learns the bus
    behind each pooled node.
    """
    if threshold <= 0:
        return Pooling(edges, 0, 0.0, 0, 0.0, ())
    flow_in: dict[str, float] = {}
    flow_out: dict[str, float] = {}
    for e in edges:
        flow_out[e.source] = flow_out.get(e.source, 0.0) + e.value
        flow_in[e.target] = flow_in.get(e.target, 0.0) + e.value
    # only bus carriers with a flow: one out of focus is not folded, just absent
    throughput = {
        b: max(flow_in.get(b, 0.0), flow_out.get(b, 0.0))
        for b in bus_carriers
        if b in flow_in or b in flow_out
    }
    largest = max(throughput.values(), default=0.0)
    minor = {b for b, t in throughput.items() if t < threshold * largest}
    across, majors_across = _across(edges, throughput, minor)

    def verdict(e: Edge) -> tuple[str, bool] | None:
        """None to keep; `(bus, supplies)` to pool on that side; `_DROP`."""
        ends = [b for b in (e.source, e.target) if b in throughput]
        majors = [b for b in ends if b not in minor]
        if not ends:
            return None
        if not majors:
            return _DROP
        if len(majors) > 1:
            return None
        bus = majors[0]
        if len(ends) == 1:
            # the other side of the node: where a converter fed by the bus
            # sends, or where one feeding the bus takes from
            supplies = e.target == bus
            other = (e.source if supplies else e.target, not supplies)
            beyond = across.get(other, set())
            loop = int(bus in beyond)
            if majors_across.get(other, 0) - loop:
                return None
            if len(beyond) == loop and e.value >= threshold * throughput[bus]:
                return None
        return (bus, e.target == bus)

    pools: dict[tuple[str, bool], float] = {}
    for e in edges:
        key = verdict(e)
        if key is not None and key != _DROP:
            pools[key] = pools.get(key, 0.0) + e.value
    shown = {k for k, v in pools.items() if v >= threshold * throughput[k[0]]}
    kept: list[Edge] = []
    placed: set[tuple[str, bool]] = set()
    pooled, pooled_total, left_out, left_out_total = 0, 0.0, 0, 0.0
    for e in edges:
        key = verdict(e)
        if key is None:
            kept.append(e)
            continue
        if key == _DROP or key not in shown:
            left_out += 1
            left_out_total += e.value
            continue
        pooled += 1
        pooled_total += e.value
        if key in placed:
            continue
        placed.add(key)
        bus, supplies = key
        node = f"{bus} other {'supply' if supplies else 'use'}"
        raw[node] = bus
        kept.append(
            Edge(node, bus, pools[key], bus)
            if supplies
            else Edge(bus, node, pools[key], bus)
        )
    return Pooling(
        kept, pooled, pooled_total, left_out, left_out_total, tuple(sorted(minor))
    )


def merge_chains(
    edges: list[Edge], keys: dict[str, NodeKey], bus_carriers: set[str]
) -> tuple[list[Edge], dict[str, list[str]]]:
    """Return `edges` with the redundant steps of a chain drawn as one node.

    The nodes each kept node took in come with it.

    Two neighbours are one step when the first sends to nothing but the
    second and the second takes from nothing but the first, and they are one
    carrier (`coal supply` -> `coal`, `urban decentral heat` -> its load) or
    the first is fed itself (`oil primary` -> `oil refining`, a charger into
    its battery); a source the network starts from (wind into AC) is never
    folded away. So are two the display names letter alike when the first
    sends to nothing but the second (the `electricity distribution grid`
    link into the `low voltage` bus, both "Distribution grid"). A merged node
    keeps the name and colour of the demand it ends in, or else of its
    upstream-most bus carrier (`_head`). A chain that is a whole flow from a
    source to a sink is split after its first bus carrier, so it still draws
    as a flow.
    """
    steps = _steps(edges, keys)
    # a step's source sends nowhere else, so each node has at most one step out
    after = dict(steps)
    order = list(dict.fromkeys(n for e in edges for n in (e.source, e.target)))
    sinks = set(order) - {e.source for e in edges}
    keep: dict[str, str] = {}
    members: dict[str, list[str]] = {}
    for group in _split_whole_flows(_chains(order, steps), edges, after, bus_carriers):
        head = _head(_path(group, after), keys, bus_carriers, sinks)
        keep.update(dict.fromkeys(group, head))
        if len(group) > 1:
            members[head] = [n for n in group if n != head]
    merged: dict[tuple[str, str, str], float] = {}
    for e in edges:
        source, target = keep[e.source], keep[e.target]
        if source != target:
            key = (source, target, e.carrier)
            merged[key] = merged.get(key, 0.0) + e.value
    return [Edge(s, t, v, c) for (s, t, c), v in merged.items()], members


def _steps(edges: list[Edge], keys: dict[str, NodeKey]) -> set[tuple[str, str]]:
    """Return the `(source, target)` pairs `merge_chains` draws as one node."""
    targets: dict[str, set[str]] = {}
    sources: dict[str, set[str]] = {}
    for e in edges:
        targets.setdefault(e.source, set()).add(e.target)
        sources.setdefault(e.target, set()).add(e.source)

    def shown(node: str) -> str:
        dimension, value = keys[node]
        return display_name(value if node == value else node, dimension)

    def joins(e: Edge) -> bool:
        if e.source == e.target or e.source in targets.get(e.target, set()):
            return False
        # a pass-through: the source sends nowhere else, so nothing is hidden
        if targets[e.source] != {e.target}:
            return False
        # one carrier on both sides, or a converter inside the network; never
        # a source the network starts from, which is what the sankey is for
        same = keys[e.source][1] == keys[e.target][1]
        fed = e.source in sources
        if sources[e.target] == {e.source} and (same or fed):
            return True
        return shown(e.source) == shown(e.target)

    return {(e.source, e.target) for e in edges if joins(e)}


def _chains(order: list[str], steps: set[tuple[str, str]]) -> list[list[str]]:
    """Return the nodes of `order` grouped along `steps`, each group in `order`."""
    parent = {n: n for n in order}

    def root(node: str) -> str:
        while parent[node] != node:
            node = parent[node]
        return node

    for source, target in sorted(steps):
        parent[root(target)] = root(source)
    groups: dict[str, list[str]] = {}
    for node in order:
        groups.setdefault(root(node), []).append(node)
    return list(groups.values())


def _split_whole_flows(
    groups: list[list[str]],
    edges: list[Edge],
    after: dict[str, str],
    bus_carriers: set[str],
) -> list[list[str]]:
    """Return `groups`, each one that no edge leaves, split where needed.

    A group that no edge leaves (merged whole it would draw as no flow at all) is
    split after its first bus carrier, or before its last node when that is the only
    bus carrier. A group with an inner edge that is no step holds a loop (its steps all
    lead to one end, the edge leads back) and is not merged, so `break_cycles` still
    draws the loop.
    """
    group_of = {n: i for i, group in enumerate(groups) for n in group}
    crossed: set[int] = set()
    looped: set[int] = set()
    for e in edges:
        i, j = group_of[e.source], group_of[e.target]
        if i != j:
            crossed.update((i, j))
        elif after.get(e.source) != e.target:
            looped.add(i)
    out: list[list[str]] = []
    for i, group in enumerate(groups):
        if i in looped:
            out.extend([n] for n in group)
        elif len(group) > 1 and i not in crossed:
            path = _path(group, after)
            cut = next(
                (k for k, n in enumerate(path[:-1]) if n in bus_carriers),
                len(path) - 2,
            )
            out.extend([path[: cut + 1], path[cut + 1 :]])
        else:
            out.append(group)
    return out


def _path(group: list[str], after: dict[str, str]) -> list[str]:
    """Return the nodes of `group` in flow order along the steps in `after`.

    A group is merged one-to-one or by name, so its steps never branch upstream of a
    node.
    """
    inside = set(group)
    fed = {after[n] for n in group if after.get(n) in inside}
    path = [next((n for n in group if n not in fed), group[0])]
    inside.discard(path[0])
    while (nxt := after.get(path[-1])) in inside:
        path.append(nxt)
        inside.discard(nxt)
    return path + [n for n in group if n in inside]


def _head(
    path: list[str],
    keys: dict[str, NodeKey],
    bus_carriers: set[str],
    sinks: set[str],
) -> str:
    """Return the node a merged chain `path` keeps.

    A chain that ends in a demand reads by that demand: the demand itself when it is a
    carrier of its own, else the last bus carrier. Any other chain reads by its
    upstream-most bus carrier, else its first node.
    """
    buses = [n for n in path if n in bus_carriers]
    last = path[-1]
    if last in sinks:
        if last not in bus_carriers and keys[last][1] not in buses:
            return last
        if buses:
            return buses[-1]
    return buses[0] if buses else path[0]


def _count(n: int, noun: str) -> str:
    """`n noun`, plural unless one."""
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def _listed(names: list[str]) -> str:
    """Return the first `_LISTED` of `names` and a count of the rest."""
    more = len(names) - _LISTED
    return ", ".join(names[:_LISTED]) + (f" and {more} more" if more > 0 else "")


def _pooling_notes(pooling: Pooling, threshold: float, unit: str | None) -> list[str]:
    """Return what the pooling did, for the reader."""
    share = f"{threshold:.0%}" if threshold >= 0.01 else f"{threshold:.1%}"  # noqa: PLR2004
    notes: list[str] = []
    if pooling.minor:
        refs = [carrier_ref(cut(b, _NAME_CHARS), "bus_carrier") for b in pooling.minor]
        notes.append(
            f"{_count(len(pooling.minor), 'small carrier')}, each under {share} of "
            f"the largest, folded into their neighbours' other: {_listed(refs)}"
        )
    if pooling.pooled:
        notes.append(
            f"{_count(pooling.pooled, 'small flow')}, each under {share} of their "
            f"carrier's total, pooled as other "
            f"({format_quantity(pooling.pooled_total, unit)})"
        )
    if pooling.left_out:
        notes.append(
            f"{_count(pooling.left_out, 'small flow')} left out, too small to show "
            f"even pooled ({format_quantity(pooling.left_out_total, unit)} in all)"
        )
    return notes


class SankeySource:
    """Energy balance of one network as a sankey."""

    name: Final = "sankey"
    binds: Final = "records"

    def render(self, definition: SankeyChart, bound: Bound) -> ChartPayload:
        """Compute the balance, build the edges and return them as the sankey."""
        params = definition.query
        rows, unit, mass, bus_carriers, link_buses = _balance_rows(definition, bound)
        if not rows:
            if params.bus_carrier is not None:
                msg = f"bus_carrier: no flow touches {params.bus_carrier!r}"
            else:
                msg = "the network has no energy flow to draw"
            raise UnprocessableError(msg)
        own_flows = _own_flows(rows)
        _sort_rows(rows)
        edges, raw, own_ports, _noise = _edges(rows, bus_carriers, link_buses)
        notes: list[str] = []
        if mass:
            refs = [
                f"{carrier_ref(cut(c, _NAME_CHARS), 'bus_carrier')} "
                f"({cut(u, _NAME_CHARS)})"
                for c, u in sorted(mass.items())
            ]
            notes.append(f"mass carriers left out, not energy: {_listed(refs)}")
        if own_flows:
            notes.append(
                f"{_count(own_flows, 'flow')} with no carrier of their own drawn as "
                "the supply or load of the carrier they sit on"
            )
        if own_ports:
            notes.append(
                f"{own_ports} link flows on a bus carrier named like the link "
                "are the bus itself, not drawn"
            )
        if params.bus_carrier is not None and not edges:
            msg = f"bus_carrier: no flow touches {params.bus_carrier!r}"
            raise UnprocessableError(msg)
        pooling = _pool_small(edges, bus_carriers, params.threshold, raw)
        edges = pooling.edges
        notes.extend(_pooling_notes(pooling, params.threshold, unit))
        if not edges:
            msg = "threshold: every flow is under it; lower the threshold"
            raise UnprocessableError(msg)
        _require_within_caps(edges)
        keys: dict[str, NodeKey] = {}
        for e in edges:
            for node in (e.source, e.target):
                keys[node] = (
                    ("bus_carrier", node)
                    if node in bus_carriers
                    else ("carrier", raw.get(node, node))
                )
        members: dict[str, list[str]] = {}
        # a focused chart is one bus carrier's balance: every step is drawn
        if params.merge_chains and params.bus_carrier is None:
            edges, members = merge_chains(edges, keys, bus_carriers)
        data, loop_notes = sankey_data(edges, keys, unit, members)
        return ChartPayload(
            data=data,
            unit=unit,
            notes=[*notes, *loop_notes],
            carriers=carrier_styles(
                list(bound.locals.values()), {value for _, value in keys.values()}
            ),
        )

    def title(self, definition: SankeyChart) -> str:
        """Return the generic subject and form title."""
        return default_title(definition)

    def lint(self, definition: SankeyChart, payload: ChartPayload) -> ChartLint:  # noqa: ARG002
        """Return what the payload draws, counted as its kind."""
        return sankey_lint(payload)

    def check(self, definition: SankeyChart) -> None:
        """No rule beyond the variant's own."""


SOURCE = SankeySource()
