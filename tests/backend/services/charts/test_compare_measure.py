"""One compared member's measure: its period and horizon, the horizon order,
the refused and empty measures, and the cost-type and sector cuts.
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import CompareQuery
from pypsa_app.backend.services.charts.sources.compare_measure import (
    Member,
    measure,
    measure_query,
    members_of,
    ordinal,
)
from recordstats import StatisticsQuery
from tests.recordstats.fixtures import group_of

if TYPE_CHECKING:
    from pypsa_app.backend.services.charts.sources.compare_measure import Time
    from tests.recordstats.fixtures import FixtureStore


def first_member(stats_fixtures: FixtureStore, name: str) -> Member:
    f = stats_fixtures.get(name)
    [member] = members_of(f.records[:1], f.networks[:1], None)
    return member


@group_of("scenarios", "measure")
def test_a_single_period_member_has_no_period(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("scenarios")
    for asked in (None, 2030):
        [member] = members_of(f.records[:1], f.networks[:1], asked)
        assert member.period is None


@group_of("multi_period")
def test_a_multi_period_member_takes_its_last_period(
    stats_fixtures: FixtureStore,
) -> None:
    assert first_member(stats_fixtures, "multi_period").period == 2040


@group_of("multi_period")
def test_a_multi_period_member_takes_an_asked_period(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("multi_period")
    [member] = members_of(f.records, f.networks, 2035)
    assert member.period == 2035


@group_of("multi_period")
def test_an_asked_period_the_member_lacks_is_refused(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("multi_period")
    with pytest.raises(UnprocessableError, match="no investment period 2099"):
        members_of(f.records, f.networks, 2099)


@group_of("multi_period")
def test_a_multi_period_member_measures_its_period_alone(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("multi_period")
    supply = StatisticsQuery(metric="supply", networks=f.networks)
    engine = stats_fixtures.compute(supply, f).frame.groupby("period")["value"].sum()
    assert engine.nunique() == 3

    for asked, period in ((None, 2040), (2030, 2030)):
        [member] = members_of(f.records, f.networks, asked)
        measured = measure_query(member, CompareQuery(metric="supply"))
        assert measured.rows["value"].sum() == pytest.approx(engine[period])


@group_of("pathway")
def test_pathway_horizons_rise_with_the_order(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("pathway")
    horizons = [m.horizon for m in members_of(f.records, f.networks, None)]
    assert None not in horizons
    assert horizons == sorted(horizons)
    assert len(set(horizons)) == len(horizons)


@group_of("scenarios", "measure")
@pytest.mark.parametrize(
    ("horizons", "expected"),
    [
        ((2030, 2040, 2050), True),
        ((2030, 2030), False),
        ((2040, 2030), False),
        ((2030, None), False),
        ((None, None), False),
    ],
)
def test_ordinal_needs_strictly_rising_horizons(
    stats_fixtures: FixtureStore,
    horizons: tuple[int | None, ...],
    expected: bool,  # noqa: FBT001 a parametrized expectation
) -> None:
    base = first_member(stats_fixtures, "scenarios")
    members = [dataclasses.replace(base, horizon=h) for h in horizons]
    assert ordinal(members) is expected


@group_of("scenarios", "measure")
def test_storage_on_a_non_capacity_metric_is_refused(
    stats_fixtures: FixtureStore,
) -> None:
    member = first_member(stats_fixtures, "scenarios")
    with pytest.raises(UnprocessableError, match="storage works on the capacity"):
        measure(member, "supply", storage=True)


@group_of("scenarios", "measure")
@pytest.mark.parametrize(
    ("cost_type", "time", "columns"),
    [
        (False, "total", ["carrier", "bus_carrier", "sector", "value"]),
        (True, "total", ["carrier", "bus_carrier", "sector", "cost_type", "value"]),
        (False, "month", ["carrier", "bus_carrier", "sector", "month", "value"]),
        (
            True,
            "snapshot",
            ["carrier", "bus_carrier", "sector", "snapshot", "cost_type", "value"],
        ),
    ],
)
def test_no_asked_bus_carrier_present_skips_the_engine(
    stats_fixtures: FixtureStore,
    cost_type: bool,  # noqa: FBT001 a parametrized knob
    time: Time,
    columns: list[str],
) -> None:
    member = first_member(stats_fixtures, "scenarios")
    out = measure(
        member,
        "supply",
        bus_carrier=["unobtainium", "phlogiston"],
        cost_type=cost_type,
        time=time,
    )
    assert out.ran is False
    assert out.notes == [
        f"{member.id} has no unobtainium",
        f"{member.id} has no phlogiston",
    ]
    assert out.rows.empty
    assert list(out.rows.columns) == columns
