"""The catalogue is pure: a profile goes in and entries come out."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.schemas.charts import MAX_SERIES
from pypsa_app.backend.services.charts import limits
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.charts.profile import record_profile
from pypsa_app.backend.services.charts.recipes import recipe, recipes
from pypsa_app.backend.services.charts.recipes import results as results_module
from pypsa_app.backend.services.charts.recipes.results import sector_bus_carriers
from pypsa_app.backend.services.charts.registry import render_definition
from pypsa_app.backend.services.charts.sources import statistics as statistics_source
from tests.backend.services.charts.helpers import bound_over, per_fixture
from tests.support.catalogue import MONDAY, bus, catalogue, make

if TYPE_CHECKING:
    from pypsa_app.backend.schemas.catalogue import (
        BusCarrierProfile,
        CatalogueEntry,
        RecordProfile,
    )
    from tests.recordstats.fixtures import FixtureStore


def by_slug(entries: list[CatalogueEntry]) -> dict[str, CatalogueEntry]:
    return {e.slug: e for e in entries}


def drawn(entries: list[CatalogueEntry]) -> list[str]:
    return [e.slug for e in entries if e.definition is not None]


def test_solved_hourly_year_draws_the_ten() -> None:
    profile = make(storage_carriers=["battery"], generator_carriers=["gas"])
    entries = by_slug(catalogue(profile, "n"))
    assert [s for s, e in entries.items() if e.definition] == [
        "energy-flows",
        "emissions",
        "balance-week",
        "balance-horizon",
        "cost-treemap",
        "commodity-prices",
        "price-duration",
        "storage-dispatch",
        "generator-dispatch",
        "capacity-map",
    ]
    week = entries["balance-week"].definition
    assert week.query.window.start == MONDAY
    assert week.query.window.end == MONDAY + timedelta(days=7)
    assert week.query.groupby_time == "none"
    assert week.fold == 12
    horizon = entries["balance-horizon"].definition
    assert horizon.query.step == "W"
    assert horizon.fold == 12
    prices = entries["commodity-prices"].definition
    assert prices.query.filters.bus_carrier == ["AC"]
    assert prices.query.weighting == "load"
    duration = entries["price-duration"].definition
    assert duration.marks.mean
    assert duration.marks.above == [100]
    assert duration.marks.below == [10]
    assert all(e.definition.networks == ["n"] for e in entries.values() if e.definition)


def test_order_slugs_and_roles() -> None:
    slugs = [e.slug for e in recipes("network")]
    assert len(set(slugs)) == len(slugs)
    assert slugs[0] == "energy-flows"
    assert slugs[-1] == "capacity-map"
    assert [e.slug for e in catalogue(make(), "n")] == slugs
    assert all(e.role.strip().endswith(".") for e in recipes("network"))


def test_unsolved_skips_everything() -> None:
    entries = catalogue(make(solved=False), "n")
    assert len(entries) == len(recipes("network"))
    assert {e.skipped for e in entries} == {"UNSOLVED"}
    assert all(e.definition is None for e in entries)


def test_multi_period_facets_and_one_total() -> None:
    entries = by_slug(catalogue(make(multi_period=True, periods=[2030, 2040]), "n"))
    assert entries["cost-treemap"].skipped == "ONE_TOTAL"
    assert entries["energy-flows"].skipped == "ONE_TOTAL"
    assert entries["capacity-map"].skipped == "ONE_TOTAL"
    assert entries["balance-week"].skipped == "NO_WEEK"
    assert entries["balance-horizon"].definition.facet == "period"
    assert entries["commodity-prices"].definition.facet == "period"
    assert entries["price-duration"].definition.facet == "period"


def test_too_many_periods() -> None:
    entries = by_slug(
        catalogue(make(multi_period=True, periods=list(range(2020, 2030))), "n")
    )
    for slug in (
        "balance-week",
        "balance-horizon",
        "commodity-prices",
        "price-duration",
        "emissions",
    ):
        assert entries[slug].skipped == "TOO_MANY_PERIODS"
    nine = by_slug(
        catalogue(make(multi_period=True, periods=list(range(2020, 2029))), "n")
    )
    assert nine["balance-week"].skipped == "NO_WEEK"
    assert nine["balance-horizon"].definition is not None


def test_max_panels_matches_the_render_limit() -> None:
    assert results_module.MAX_PANELS == limits.MAX_PANELS


def test_weighted_snapshots_draw_each_as_it_is() -> None:
    profile = make(
        snapshot_count=100,
        weighted_hours=4800.0,
        snapshot_step=timedelta(days=2),
    )
    entries = by_slug(catalogue(profile, "n"))
    assert entries["balance-week"].skipped == "NO_WEEK"
    horizon = entries["balance-horizon"].definition
    assert horizon.form == "area"
    assert horizon.query.groupby_time == "none"


def test_no_time_axis() -> None:
    entries = by_slug(
        catalogue(make(snapshot_start=None, snapshot_end=None, horizon=None), "n")
    )
    assert entries["balance-week"].skipped == "NO_TIME_AXIS"
    assert entries["balance-horizon"].definition.form == "bar"


def test_short_horizon_has_no_window_and_daily_step() -> None:
    profile = make(
        horizon=timedelta(days=5),
        snapshot_count=120,
        weighted_hours=120.0,
        snapshot_end=MONDAY + timedelta(days=4, hours=23),
    )
    entries = by_slug(catalogue(profile, "n"))
    assert entries["balance-week"].definition.query.window is None
    assert entries["balance-horizon"].definition.query.step == "D"


def test_a_wednesday_start_takes_the_next_monday() -> None:
    wednesday = datetime(2013, 1, 2, tzinfo=UTC)
    profile = make(
        snapshot_start=wednesday,
        snapshot_end=wednesday + timedelta(days=364, hours=23),
    )
    window = by_slug(catalogue(profile, "n"))["balance-week"].definition.query.window
    assert window.start == MONDAY
    assert window.end == MONDAY + timedelta(days=7)


def test_no_full_week_after_a_monday() -> None:
    profile = make(
        horizon=timedelta(days=8),
        snapshot_start=datetime(2013, 1, 2, tzinfo=UTC),
        snapshot_end=datetime(2013, 1, 9, 23, tzinfo=UTC),
        snapshot_count=192,
        weighted_hours=192.0,
    )
    assert by_slug(catalogue(profile, "n"))["balance-week"].skipped == "NO_WEEK"


def coupled(*buses: BusCarrierProfile) -> RecordProfile:
    return make(bus_carriers=[bus("AC", count=5), *buses])


def test_sector_coupled_facets_by_sector() -> None:
    profile = coupled(
        bus("low voltage", count=5),
        bus("urban central heat", count=2),
        bus("H2", count=2, load=0.0),
        bus("gas", count=1, load=0.0),
        bus("co2 atmosphere", count=1, load=0.0, mass=True, unit="t_co2"),
        bus("misc", count=1),
    )
    assert sector_bus_carriers(profile) == {
        "Power": ["AC", "low voltage"],
        "Heat": ["urban central heat"],
    }
    entries = by_slug(catalogue(profile, "n"))
    for slug in ("balance-week", "balance-horizon"):
        chart = entries[slug].definition
        assert chart.facet == "sector"
        assert chart.fold == MAX_SERIES - 1
        assert chart.query.groupby == ["carrier", "bus_carrier"]
        assert chart.query.filters.bus_carrier == [
            "AC",
            "low voltage",
            "urban central heat",
        ]


def test_one_sector_draws_the_electricity_bus() -> None:
    week = by_slug(catalogue(coupled(bus("low voltage")), "n"))["balance-week"]
    assert week.definition.facet is None
    assert week.definition.query.groupby == ["carrier"]
    assert week.definition.query.filters.bus_carrier == "AC"
    assert week.definition.fold == 12


def test_a_sector_without_load_has_no_panel() -> None:
    profile = coupled(bus("H2", count=2, load=0.0))
    assert sector_bus_carriers(profile) == {"Power": ["AC"]}
    assert by_slug(catalogue(profile, "n"))["balance-week"].definition.facet is None


def test_no_emissions() -> None:
    entries = by_slug(catalogue(make(emission_factors={}), "n"))
    assert entries["emissions"].skipped == "NO_EMISSIONS"
    atmosphere = by_slug(catalogue(make(emission_factors={}, atmosphere="co2"), "n"))[
        "emissions"
    ]
    assert atmosphere.definition is not None


def test_no_load_and_no_electricity() -> None:
    entries = by_slug(catalogue(make(bus_carriers=[bus("AC", load=0.0)]), "n"))
    assert entries["commodity-prices"].skipped == "NO_LOAD"
    # A sector model loads electricity on `low voltage`: the curve still draws.
    assert entries["price-duration"].definition is not None
    entries = by_slug(catalogue(make(bus_carriers=[]), "n"))
    for slug in ("balance-week", "price-duration", "capacity-map"):
        assert entries[slug].skipped == "NO_ELECTRICITY"


def test_electricity_rule() -> None:
    assert make(bus_carriers=[bus("AC"), bus("DC", count=9)]).electricity == "AC"
    assert make(bus_carriers=[bus("DC", count=2), bus("H", count=5)]).electricity == "H"
    assert make(bus_carriers=[bus("b", count=2), bus("a", count=2)]).electricity == "a"
    co2 = bus("co2", count=9, mass=True, unit="t_co2")
    assert make(bus_carriers=[co2, bus("DC")]).electricity == "DC"
    assert make(bus_carriers=[co2]).electricity is None


@pytest.mark.parametrize(
    "fixture",
    per_fixture(
        "ac_dc_meshed", "storage_hvdc", "model_energy", "multi_period", "scigrid_de"
    ),
)
def test_every_drawn_definition_renders(
    stats_fixtures: FixtureStore, fixture: str
) -> None:
    member = stats_fixtures.get(fixture).members[0]
    profile = record_profile(member.record)
    for entry in catalogue(profile, member.id):
        if entry.definition is None:
            continue
        definition = parse_definition(entry.definition.model_dump(mode="json"))
        render_definition(definition, bound_over("records", {member.id: member.record}))


def test_dispatch_entries_build_one_network_chart() -> None:
    entries = by_slug(
        catalogue(make(storage_carriers=["battery"], generator_carriers=["gas"]), "n")
    )
    for slug, form in (
        ("storage-dispatch", "storage"),
        ("generator-dispatch", "generator"),
    ):
        chart = entries[slug].definition
        assert (chart.source, chart.form, chart.networks) == ("dispatch", form, ["n"])
        assert chart.query.carrier is None


@pytest.mark.parametrize(
    ("over", "reason"),
    [
        ({"solved": False}, "UNSOLVED"),
        ({"snapshot_start": None}, "NO_TIME_AXIS"),
        ({"multi_period": True, "periods": [2030, 2040]}, "NOT_FLAT"),
        ({"stochastic": True}, "NOT_FLAT"),
        ({"snapshot_count": 50_001}, "TOO_MANY_SNAPSHOTS"),
    ],
)
def test_storage_dispatch_skip_reasons(over: dict, reason: str) -> None:
    profile = make(storage_carriers=["battery"], generator_carriers=["gas"], **over)
    assert by_slug(catalogue(profile, "n"))["storage-dispatch"].skipped == reason


def test_no_storage_and_no_generator() -> None:
    entries = by_slug(catalogue(make(generator_carriers=["gas"]), "n"))
    assert entries["storage-dispatch"].skipped == "NO_STORAGE"
    assert entries["generator-dispatch"].definition is not None
    entries = by_slug(catalogue(make(storage_carriers=["battery"]), "n"))
    assert entries["generator-dispatch"].skipped == "NO_GENERATOR"
    assert entries["storage-dispatch"].definition is not None


def test_only_storage_dispatch_is_row_capped() -> None:
    profile = make(
        storage_carriers=["battery"], generator_carriers=["gas"], snapshot_count=100_000
    )
    entries = by_slug(catalogue(profile, "n"))
    assert entries["storage-dispatch"].skipped == "TOO_MANY_SNAPSHOTS"
    assert entries["generator-dispatch"].definition is not None
    # generation is averaged, so a long horizon still draws
    long = make(generator_carriers=["gas"], snapshot_count=1_000_000)
    assert by_slug(catalogue(long, "n"))["generator-dispatch"].definition is not None


def test_skip_order_puts_time_axis_before_not_flat() -> None:
    profile = make(snapshot_start=None, stochastic=True)
    assert (
        by_slug(catalogue(profile, "n"))["storage-dispatch"].skipped == "NO_TIME_AXIS"
    )


def test_max_rows_matches_the_render_limit() -> None:
    assert results_module.MAX_ROWS == limits.MAX_ROWS


def test_max_area_points_matches_the_render_limit() -> None:
    assert results_module.MAX_AREA_POINTS == statistics_source.MAX_AREA_POINTS


def test_balances_stay_within_the_area_limit() -> None:
    fine = make(snapshot_step=timedelta(minutes=10), snapshot_count=52_560)
    week = by_slug(catalogue(fine, "n"))["balance-week"].definition
    assert (week.query.groupby_time, week.query.step) == ("mean", "D")
    coarse = make(snapshot_count=1001, weighted_hours=1001 * 48.0)
    horizon = by_slug(catalogue(coarse, "n"))["balance-horizon"].definition
    assert (horizon.form, horizon.query.groupby_time) == ("bar", "sum")


def test_a_network_with_many_bus_carriers_keeps_its_charts() -> None:
    zones = [bus("AC"), *(bus(f"zone {i}") for i in range(500))]

    entries = by_slug(catalogue(make(bus_carriers=zones)))

    prices = entries["commodity-prices"].definition
    assert len(prices.query.filters.bus_carrier) == 501
    # The client sends the definition back to render it.
    assert parse_definition(prices.model_dump(mode="json")) == prices


def test_a_recipe_is_found_by_slug() -> None:
    assert recipe("energy-flows").title == "Energy flows"
    assert recipe("scorecard").subject == "run"


def test_an_unknown_recipe_slug_raises_key_error() -> None:
    with pytest.raises(KeyError):
        recipe("no-such-recipe")
