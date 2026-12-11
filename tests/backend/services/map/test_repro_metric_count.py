"""Repro: the map preflight counts members the metric cannot produce."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pandas as pd
import pypsa

from pypsa_app.backend.services.map.catalog import statistic_query
from pypsa_app.backend.services.map.values import network_source_values
from pypsa_app.backend.workdir.record import write_network_record
from recordstats import open_record
from tests.recordstats.networks import solved

if TYPE_CHECKING:
    from pathlib import Path


def _network() -> pypsa.Network:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=6, freq="h"))
    n.add("Carrier", ["AC", "AC line", "wind", "gas", "demand"])
    n.add("Bus", ["a0", "a1", "a2"], carrier="AC")
    n.add(
        "Line", "l1", bus0="a0", bus1="a1", s_nom=100, carrier="AC line", x=0.1, r=0.01
    )
    n.add(
        "Line", "l2", bus0="a1", bus1="a2", s_nom=100, carrier="AC line", x=0.1, r=0.01
    )
    n.add(
        "Generator",
        "wind1",
        bus="a0",
        carrier="wind",
        p_nom=10.0,
        p_max_pu=pd.Series([0.2, 0.9, 0.5, 1.0, 0.1, 0.7], index=n.snapshots),
    )
    n.add("Generator", "gas1", bus="a1", carrier="gas", p_nom=50.0, marginal_cost=5)
    n.add(
        "Load", ["d0", "d1", "d2"], bus=["a0", "a1", "a2"], carrier="demand", p_set=2.0
    )
    return n


def test_repro_curtailment_counts_only_the_assets_it_reads(tmp_path: Path) -> None:
    path = tmp_path / "rec"
    write_network_record(solved(_network()), path)
    with open_record(path) as reader:
        query = statistic_query(
            "curtailment", "bus", "AC", is_datetime=reader.snapshot_is_timestamp
        )
        # Only `wind1` has a `p_max_pu` series; gas, loads and lines are not read.
        assert reader.statistics_members(query) == 1
    full = network_source_values(
        path, None, "bus", "s:curtailment", step="snapshot", start=None, end=None
    )
    assert full.members == ["a0"]
