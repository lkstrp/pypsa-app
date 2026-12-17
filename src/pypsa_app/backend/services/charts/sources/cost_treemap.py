"""The `cost_treemap` source: system cost by sector, then carrier.

`system_cost` grouped by `[bus_carrier, carrier]` as the engine reports it,
each row placed in its sector (`sectors.member_sector`: the carrier's, else its
bus carrier's, else `Other`) and summed per (sector, carrier), so a carrier's
costs and revenues net out before any sign split. Sectors run in `SECTORS`
order, `Other` last; an empty or missing name is `unassigned` (as in the
sankey).

A leaf keeps its sign: a negative value is a revenue, which the client draws in
a panel of its own. Values under `NOISE` of the larger side are dropped,
revenues under `REVENUE_SHARE` of the cost are a note rather than a panel, and
members and groups under `FOLD_SHARE` of their side are summed as `Other`.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Final

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import (
    ChartLint,
    ChartPayload,
    CostTreemapChart,
    TreeData,
    TreeNode,
)
from pypsa_app.backend.services.charts.aggregate import pair_frame
from pypsa_app.backend.services.charts.bound import Bound
from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.services.charts.lint import tree_lint
from pypsa_app.backend.services.charts.quantity import format_quantity
from pypsa_app.backend.services.charts.sectors import OTHER, SECTORS, member_sector
from pypsa_app.backend.services.charts.titles import default_title

if TYPE_CHECKING:
    import pandas as pd


ROOT = "system_cost"
# A value under this share of the larger side (costs or revenues) is float noise.
NOISE = 1e-6
# Members and groups under this share of their side are summed as `Other`.
FOLD_SHARE = 0.005
# Revenues under this share of the costs are a note, not a panel.
REVENUE_SHARE = 0.01

# (sector, carrier, signed value)
Row = tuple[str, str, float]


def _signed(value: object) -> float | None:
    """`value` as a float, None when it is missing, non-finite or zero."""
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number != 0 else None


def sector_rows(frame: pd.DataFrame) -> list[Row]:
    """`frame`'s values summed per (sector, carrier), in frame order."""
    sums: dict[tuple[str, str], float] = {}
    for bus, carrier, raw in zip(
        frame["bus_carrier"], frame["carrier"], frame["value"], strict=True
    ):
        value = _signed(raw)
        if value is None:
            continue
        key = (member_sector(str(carrier), str(bus) if bus else None), str(carrier))
        sums[key] = sums.get(key, 0.0) + value
    return [(s, c, v) for (s, c), v in sums.items() if _signed(v) is not None]


def _fold(rows: list[Row]) -> tuple[list[Row], int]:
    """One side's rows with small groups and members summed as `Other`.

    Groups under `FOLD_SHARE` of the side join the `Other` group when there
    are two of them or an `Other` group already; within a group, two or more
    members under the share become one `Other` member, unless every member is
    small. Returns the rows and how many members were summed away.
    """
    total = sum(abs(v) for *_, v in rows)
    groups: dict[str, dict[str, float]] = {}
    for sector, carrier, value in rows:
        members = groups.setdefault(sector, {})
        members[carrier] = members.get(carrier, 0.0) + value
    sums = {g: sum(abs(v) for v in ms.values()) for g, ms in groups.items()}
    small = [g for g, s in sums.items() if g != OTHER and s < FOLD_SHARE * total]
    if len(small) >= 2 or (small and OTHER in groups):  # noqa: PLR2004 one gains nothing
        merged = groups.setdefault(OTHER, {})
        for g in small:
            for carrier, value in groups.pop(g).items():
                merged[carrier] = merged.get(carrier, 0.0) + value
    folded = 0
    out: list[Row] = []
    for sector, members in groups.items():
        tiny = {c: v for c, v in members.items() if abs(v) < FOLD_SHARE * total}
        if len(tiny) >= 2 and len(tiny) < len(members):  # noqa: PLR2004 as above
            kept = {c: v for c, v in members.items() if c not in tiny}
            kept[OTHER] = kept.get(OTHER, 0.0) + sum(tiny.values())
            members = kept  # noqa: PLW2901 the folded members replace the raw ones
            folded += len(tiny)
        out.extend((sector, c, v) for c, v in members.items())
    return out, folded


def _order(sector: str) -> tuple[bool, int]:
    """Sectors in `SECTORS` order, unknown ones after, `Other` last."""
    rank = SECTORS.index(sector) if sector in SECTORS else len(SECTORS)
    return sector == OTHER, rank


def tree_data(rows: list[Row]) -> TreeData:
    """`rows` as a two-level tree under the cost root: sectors, then carriers."""
    groups: dict[str, list[TreeNode]] = {}
    for sector, carrier, value in rows:
        leaf = TreeNode(name=carrier, dimension="carrier", value=value)
        groups.setdefault(sector, []).append(leaf)
    if not groups:
        msg = "every value is zero; nothing to draw"
        raise UnprocessableError(msg)
    children = [
        TreeNode(name=sector, dimension="sector", children=groups[sector])
        for sector in sorted(groups, key=_order)
    ]
    return TreeData(root=TreeNode(name=ROOT, dimension="total", children=children))


def arrange(rows: list[Row], unit: str | None) -> tuple[list[Row], list[str]]:
    """Return the rows to draw and the notes on what was left out or summed."""
    cost = sum(v for *_, v in rows if v > 0)
    revenue = -sum(v for *_, v in rows if v < 0)
    floor = NOISE * max(cost, revenue)
    rows = [r for r in rows if abs(r[2]) >= floor]
    costs = [r for r in rows if r[2] > 0]
    revenues = [r for r in rows if r[2] < 0]
    notes: list[str] = []
    if costs and revenues and revenue < REVENUE_SHARE * cost:
        notes.append(
            f"revenues of {format_quantity(revenue, unit)} "
            f"({100 * revenue / cost:.2g} % of the cost) are not drawn"
        )
        revenues = []
    elif revenues:
        notes.append(
            f"net system cost {format_quantity(cost - revenue, unit)}"
            ": costs minus the revenues panel"
        )
    drawn: list[Row] = []
    folded = 0
    for side in (costs, revenues):
        if side:
            kept, count = _fold(side)
            drawn.extend(kept)
            folded += count
    if folded:
        notes.append(f"{folded} items under {FOLD_SHARE:.1%} each summed as Other")
    return drawn, notes


class CostTreemapSource:
    """System cost of one network as a tree."""

    name: Final = "cost_treemap"
    binds: Final = "records"

    def render(
        self,
        definition: CostTreemapChart,  # noqa: ARG002
        bound: Bound,
    ) -> ChartPayload:
        """Compute the cost by (sector, carrier) and return it as the tree."""
        network_ids = list(bound.locals)
        records = list(bound.locals.values())
        frame, unit = pair_frame(
            "system_cost", ("bus_carrier", "carrier"), records, network_ids
        )
        rows, notes = arrange(sector_rows(frame), unit)
        names = {carrier for _, carrier, _ in rows}
        return ChartPayload(
            data=tree_data(rows),
            unit=unit,
            notes=notes,
            carriers=carrier_styles(records, names),
        )

    def title(self, definition: CostTreemapChart) -> str:
        """Return the generic subject and form title."""
        return default_title(definition)

    def lint(self, definition: CostTreemapChart, payload: ChartPayload) -> ChartLint:  # noqa: ARG002
        """Return what the payload draws, counted as its kind."""
        return tree_lint(payload)

    def check(self, definition: CostTreemapChart) -> None:
        """No rule beyond the variant's own."""


SOURCE = CostTreemapSource()
