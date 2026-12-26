"""The compare fixtures: a CO2-price sweep and a three-horizon pathway."""

from __future__ import annotations

from recordstats import StatisticsQuery
from tests.recordstats.fixtures import FixtureStore, group_of


def _emissions(store: FixtureStore, name: str) -> list[float]:
    fixture = store.get(name)
    query = StatisticsQuery(metric="emissions", networks=fixture.networks)
    frame = store.compute(query, fixture).frame
    column = "network" if "network" in frame.columns else None
    if column is None:
        return [float(frame["value"].sum())]
    totals = frame.groupby(column)["value"].sum()
    return [float(totals.get(m, 0.0)) for m in fixture.networks]


@group_of("scenarios")
def test_emissions_fall_as_the_price_rises(stats_fixtures: FixtureStore) -> None:
    values = _emissions(stats_fixtures, "scenarios")
    assert values[0] > 0
    assert values == sorted(values, reverse=True)
    assert values[-1] < values[0]
