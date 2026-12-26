"""The one ordered table of Python recipes: it sets display order and first look."""

from __future__ import annotations

from pypsa_app.backend.services.charts.recipes import compare, results
from pypsa_app.backend.services.charts.recipes.file import FILE
from pypsa_app.backend.services.charts.recipes.networks import NETWORKS
from pypsa_app.backend.services.charts.recipes.types import Recipe

RESULTS: tuple[Recipe, ...] = (
    Recipe(
        "energy-flows",
        "Energy flows",
        "Where the energy comes from, where it goes and what is lost on the way.",
        "network",
        lambda s: results.energy_flows(s.profile, s.path),
        first_look=True,
    ),
    Recipe(
        "emissions",
        "Emissions",
        "Which carriers emit the CO₂ of the system, and which remove it.",
        "network",
        lambda s: results.emissions(s.profile, s.path),
    ),
    Recipe(
        "balance-week",
        "Balance, first full week",
        "How supply and demand are matched hour by hour over one typical week.",
        "network",
        lambda s: results.balance_week(s.profile, s.path),
    ),
    Recipe(
        "balance-horizon",
        "Balance over the horizon",
        "How the supply mix and demand evolve across the whole horizon.",
        "network",
        lambda s: results.balance_horizon(s.profile, s.path),
        first_look=True,
    ),
    Recipe(
        "cost-treemap",
        "System cost",
        "What the system costs and which carriers the money goes to.",
        "network",
        lambda s: results.cost_treemap(s.profile, s.path),
        first_look=True,
    ),
    Recipe(
        "commodity-prices",
        "Commodity prices",
        "What each energy carrier is worth at its buses, weighted by load.",
        "network",
        lambda s: results.commodity_prices(s.profile, s.path),
    ),
    Recipe(
        "price-duration",
        "Electricity price duration",
        "How often the electricity price is high or low, and what it averages.",
        "network",
        lambda s: results.price_duration(s.profile, s.path),
    ),
    Recipe(
        "storage-dispatch",
        "Storage dispatch and state of charge",
        "When storage charges and discharges, and how full it is over time.",
        "network",
        lambda s: results.storage_dispatch(s.profile, s.path),
    ),
    Recipe(
        "generator-dispatch",
        "Generator dispatch",
        "Which technologies generate the electricity, and when.",
        "network",
        lambda s: results.generator_dispatch(s.profile, s.path),
        first_look=True,
    ),
    Recipe(
        "capacity-map",
        "Capacity map",
        "Where the optimised capacity sits, by carrier, across the network.",
        "network",
        lambda s: results.capacity_map(s.profile, s.path),
    ),
)

COMPARE: tuple[Recipe, ...] = (
    Recipe(
        "scorecard",
        "Scorecard",
        "The members' headline numbers in one table.",
        "run",
        lambda s: compare.scorecard(s.members),
    ),
    Recipe(
        "total-system-cost",
        "Total system cost",
        "What each member costs in total and which cost types make it up.",
        "run",
        lambda s: compare.total_system_cost(s.members),
    ),
    Recipe(
        "system-cost-change",
        "System cost change",
        "How each member's cost differs from the reference, by sector.",
        "run",
        lambda s: compare.system_cost_change(s.members),
    ),
    Recipe(
        "emissions-by-sector",
        "Emissions by sector",
        "Which sectors emit in each member.",
        "run",
        lambda s: compare.emissions(s.members),
    ),
    Recipe(
        "power-capacity-mix",
        "Power capacity mix",
        "Which carriers provide the electricity capacity in each member.",
        "run",
        lambda s: compare.power_capacity(s.members),
    ),
    Recipe(
        "electricity-generation-mix",
        "Electricity generation mix",
        "Each carrier's share of the electricity generated in each member.",
        "run",
        lambda s: compare.generation_mix(s.members),
    ),
    Recipe(
        "storage-capacity",
        "Storage capacity",
        "How much energy each member can store, by carrier.",
        "run",
        lambda s: compare.storage(s.members),
    ),
    Recipe(
        "mean-prices",
        "Mean prices",
        "What each energy carrier is worth on average in each member.",
        "run",
        lambda s: compare.mean_prices(s.members),
    ),
)

TABLE: tuple[Recipe, ...] = RESULTS + COMPARE + NETWORKS + FILE
