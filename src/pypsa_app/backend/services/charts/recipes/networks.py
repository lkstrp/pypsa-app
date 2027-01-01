"""The multi-network recipes: figures drawn over a caller-picked set of networks.

Each is a fixed `(source, form, query)`, and the builder adds the networks of the set.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pypsa_app.backend.services.charts.recipes.types import NetworkSet, Recipe

if TYPE_CHECKING:
    from pypsa_app.backend.schemas.charts import ChartDefinition


def _recipe(
    slug: str,
    title: str,
    role: str,
    source: str,
    form: str,
    query: dict[str, Any],
) -> Recipe:
    def build(subject: NetworkSet) -> ChartDefinition:
        # Lazy to break the import cycle through `profile`.
        from pypsa_app.backend.services.charts.definition import parse_definition  # noqa: PLC0415

        return parse_definition(
            {
                "source": source,
                "form": form,
                "query": query,
                "networks": list(subject.paths),
            }
        )

    return Recipe(slug, title, role, "networks", build)


NETWORKS: tuple[Recipe, ...] = (
    _recipe(
        "capacity-mix",
        "Capacity mix",
        "what the system built: capacity by carrier, one bar per network",
        "statistics",
        "stacked_bar",
        {"metric": "optimal_capacity", "groupby": ["carrier"]},
    ),
    _recipe(
        "compare-system-cost",
        "System cost by network",
        "what each scenario costs: system cost by carrier, one bar per network",
        "statistics",
        "bar",
        {"metric": "system_cost", "groupby": ["carrier"]},
    ),
    _recipe(
        "dispatch-weeks",
        "Dispatch of one bus carrier",
        "the hourly balance of one bus carrier; add a window for the weeks that bind, "
        "change bus_carrier for heat or hydrogen",
        "statistics",
        "area",
        {
            "metric": "energy_balance",
            "groupby": ["carrier"],
            "filters": {"bus_carrier": "AC"},
            "groupby_time": "none",
        },
    ),
    _recipe(
        "marginal-prices",
        "Marginal prices",
        "the level: load-weighted mean price per bus carrier, one bar per network",
        "statistics",
        "bar",
        {"metric": "prices", "groupby": ["bus_carrier"]},
    ),
    _recipe(
        "bus-price-duration",
        "Bus price duration",
        "the statistics: each bus carrier's price sorted descending over the share "
        "of snapshots",
        "statistics",
        "duration_curve",
        {"metric": "prices", "groupby": ["bus_carrier"], "step": "snapshot"},
    ),
    _recipe(
        "price-heatmap",
        "Price heatmap",
        "the temporal shape: daily price per bus carrier, time on x",
        "statistics",
        "heatmap",
        {"metric": "prices", "groupby": ["bus_carrier"], "step": "D"},
    ),
    _recipe(
        "compare-cost-by-sector",
        "Cost by sector",
        "what each scenario costs, split by sector",
        "compare",
        "stacked",
        {"metric": "system_cost", "by": "sector"},
    ),
    _recipe(
        "compare-emissions-change",
        "Emissions change",
        "how each scenario's emissions differ from the reference, by carrier",
        "compare",
        "delta",
        {"metric": "emissions", "by": "carrier"},
    ),
    _recipe(
        "compare-capacity-expansion",
        "Capacity expansion",
        "the capacity each scenario adds, by sector",
        "compare",
        "stacked",
        {"metric": "expanded_capacity", "by": "sector"},
    ),
    _recipe(
        "compare-transmission",
        "Transmission build",
        "the AC lines and links each scenario builds, by carrier",
        "compare",
        "stacked",
        {
            "metric": "optimal_capacity",
            "by": "carrier",
            "components": ["Line", "Link"],
            "bus_carrier": "AC",
        },
    ),
    _recipe(
        "compare-energy-balance",
        "Energy balance by sector",
        "supply and demand per scenario on every bus, by sector",
        "compare",
        "stacked",
        {"metric": "energy_balance", "by": "sector", "direction": "both"},
    ),
    _recipe(
        "compare-curtailment",
        "Curtailment",
        "the energy each scenario's generators curtail, by carrier",
        "compare",
        "stacked",
        {"metric": "curtailment", "by": "carrier", "components": ["Generator"]},
    ),
    _recipe(
        "compare-price-duration",
        "AC price duration",
        "each scenario's AC price sorted over the share of snapshots",
        "compare",
        "lines",
        {"metric": "prices", "bus_carrier": "AC", "curve": "duration"},
    ),
    _recipe(
        "compare-capacity-factors",
        "Capacity factors",
        "how hard each scenario runs its generators, by carrier",
        "compare",
        "dots",
        {"metric": "capacity_factor", "by": "carrier", "components": ["Generator"]},
    ),
    _recipe(
        "compare-market-values",
        "Market values",
        "what each carrier earns per MWh in each scenario on AC",
        "compare",
        "dots",
        {"metric": "market_value", "by": "carrier", "bus_carrier": "AC"},
    ),
    _recipe(
        "compare-investment",
        "Investment",
        "each scenario's capital cost, by carrier",
        "compare",
        "stacked",
        {"metric": "capex", "by": "carrier"},
    ),
    _recipe(
        "compare-monthly-prices",
        "Monthly AC prices",
        "each scenario's AC price by month",
        "compare",
        "lines",
        {"metric": "prices", "bus_carrier": "AC", "curve": "monthly"},
    ),
    _recipe(
        "compare-heat-supply",
        "Heat supply",
        "what supplies heat in each scenario, by carrier",
        "compare",
        "stacked",
        {"metric": "supply", "by": "carrier", "sector": ["Heat"]},
    ),
    _recipe(
        "compare-hydrogen-balance",
        "Hydrogen balance",
        "hydrogen supply and demand per scenario, by carrier",
        "compare",
        "stacked",
        {
            "metric": "energy_balance",
            "by": "carrier",
            "bus_carrier": "H2",
            "direction": "both",
        },
    ),
)
