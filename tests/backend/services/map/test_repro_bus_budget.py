"""Repro: the bus preflight count undercounts the rows the statistics query fetches."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pandas as pd
import pypsa
import pytest

from pypsa_app.backend.services.map.carriers import resolve_carrier
from pypsa_app.backend.services.map.catalog import statistic_query
from pypsa_app.backend.workdir.record import write_network_record
from recordstats import open_record
from tests.support.networks import solved

if TYPE_CHECKING:
    from pathlib import Path


def _network(*, line: bool, load_carrier: str) -> pypsa.Network:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=4, freq="h"))
    n.add("Carrier", ["AC", "AC line", "electricity", "demand"])
    n.add("Bus", ["a", "b"], carrier="AC", x=[0, 1], y=[0, 1])
    n.add(
        "Generator",
        ["ga", "gb"],
        bus=["a", "b"],
        carrier="electricity",
        p_nom=100,
        marginal_cost=[1, 2],
    )
    n.add("Load", ["la", "lb"], bus=["a", "b"], carrier=load_carrier, p_set=10)
    if line:
        n.add(
            "Line", "ab", bus0="a", bus1="b", carrier="AC line", x=0.1, r=0.01, s_nom=50
        )
    return n


def _counts(path: Path) -> tuple[int, int]:
    with open_record(path) as reader:
        resolved = resolve_carrier(reader, None)
        assert resolved is not None
        query = statistic_query(
            "energy_balance",
            "bus",
            resolved,
            step=reader.effective_step("snapshot"),
            is_datetime=reader.snapshot_is_timestamp,
        )
        frame = reader.statistics(query).frame
        fetched = len(frame[["component", "bus", "carrier"]].drop_duplicates())
        return reader.statistics_members(query), fetched


@pytest.mark.parametrize(
    ("line", "load_carrier"),
    [(True, "demand"), (False, "electricity")],
    ids=["transmission-carrier", "component-identity"],
)
def test_repro_bus_preflight_counts_every_fetched_row(
    tmp_path: Path,
    line: bool,  # noqa: FBT001
    load_carrier: str,
) -> None:
    path = tmp_path / "rec"
    write_network_record(solved(_network(line=line, load_carrier=load_carrier)), path)
    counted, fetched = _counts(path)
    assert counted >= fetched, f"preflight counts {counted}, query fetches {fetched}"
