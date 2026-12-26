"""Energy and operation metrics beyond what the parity matrix pins."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pandas as pd
import pytest

from recordstats.engine import compute_statistics
from recordstats.errors import StatisticsQueryError
from recordstats.query import StatisticsQuery
from tests.recordstats.fixtures import group_of

if TYPE_CHECKING:
    from tests.recordstats.fixtures import FixtureStore


pytestmark = group_of("ac_dc_meshed")


def _frame(
    store: FixtureStore, fixture: str, metric: str, **options: Any
) -> pd.DataFrame:
    fx = store.get(fixture)
    query = StatisticsQuery(metric=metric, networks=fx.networks, **options)
    return compute_statistics(query, fx.records).frame


def test_energy_balance_direction_matches_the_wrappers(
    stats_fixtures: FixtureStore,
) -> None:
    for direction in ("supply", "withdrawal"):
        via_direction = _frame(
            stats_fixtures,
            "ac_dc_meshed",
            "energy_balance",
            direction=direction,
            groupby=["carrier"],
        )
        wrapper = _frame(stats_fixtures, "ac_dc_meshed", direction)
        pd.testing.assert_frame_equal(via_direction, wrapper)


def test_transmission_ignores_non_branch_components(
    stats_fixtures: FixtureStore,
) -> None:
    frame = _frame(
        stats_fixtures,
        "ac_dc_meshed",
        "transmission",
        filters={"components": ["Generator"]},
    )
    assert frame.empty


@pytest.mark.parametrize(
    "bus_carrier", ["nothing-here", ["AC", "nothing-here"], "^nothing"]
)
def test_energy_balance_refuses_an_absent_bus_carrier(
    stats_fixtures: FixtureStore, bus_carrier: str | list[str]
) -> None:
    """pypsa's `bus_carrier_unit` raises for a carrier the network lacks."""
    with pytest.raises(StatisticsQueryError, match=r"filters\.bus_carrier"):
        _frame(
            stats_fixtures,
            "ac_dc_meshed",
            "energy_balance",
            filters={"bus_carrier": bus_carrier},
        )
