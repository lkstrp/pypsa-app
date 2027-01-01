"""The compare scorecard: the fixed indicators, their frame and the renewable rule."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pandas as pd
import pypsa
import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import ChartPayload, CompareChart
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.charts.registry import render_definition
from pypsa_app.backend.services.charts.sources import compare_scorecard
from pypsa_app.backend.services.charts.sources.compare_scorecard import (
    INDICATORS,
)
from pypsa_app.backend.workdir.record import write_network_record
from recordstats import StatisticsQuery, compute_statistics
from tests.backend.services.charts.helpers import (
    bound_over,
    charger_record,
    stores_record,
)
from tests.recordstats.fixtures import group_of
from tests.recordstats.networks import solved
from tests.recordstats.sector_networks import sector_network

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from tests.recordstats.fixtures import FixtureStore

_Reading = compare_scorecard._Reading


def scorecard(
    ids: Sequence[str], records: Sequence[Path], **fields: Any
) -> ChartPayload:
    raw = {"source": "compare", "form": "scorecard", "networks": list(ids), **fields}
    definition = parse_definition(CompareChart.model_validate(raw))
    return render_definition(
        definition, bound_over("records", dict(zip(ids, records, strict=True)))
    )


@pytest.fixture(scope="module")
def sweep_card(stats_fixtures: FixtureStore) -> ChartPayload:
    """The default card of the sweep, which no test edits."""
    f = stats_fixtures.get("scenarios")
    return scorecard(f.networks, f.records)


def frame(payload: ChartPayload) -> pd.DataFrame:
    return pd.DataFrame(payload.data.rows, columns=payload.data.columns)


def test_the_indicator_table_is_fixed() -> None:
    assert [i[0] for i in INDICATORS] == [
        "system_cost",
        "net_co2",
        "electricity_price",
        "renewable_share",
        "new_generation_capacity",
        "storage_energy_capacity",
        "hydrogen_production",
        "curtailment",
    ]
    assert {i[0]: i[2] for i in INDICATORS} == {
        "system_cost": "lower",
        "net_co2": "lower",
        "electricity_price": "lower",
        "renewable_share": "higher",
        "new_generation_capacity": "none",
        "storage_energy_capacity": "none",
        "hydrogen_production": "none",
        "curtailment": "lower",
    }


@group_of("scenarios", "scorecard")
def test_scorecard_frame_and_encoding(
    stats_fixtures: FixtureStore, sweep_card: ChartPayload
) -> None:
    f = stats_fixtures.get("scenarios")
    payload = sweep_card
    out = frame(payload)
    assert list(out.columns) == [
        "indicator",
        "network",
        "value",
        "unit",
        "change",
        "better",
    ]
    assert payload.data.encoding.model_dump() == {
        "x": "network",
        "series": "indicator",
        "time": False,
        "facet": None,
        "facet_axes": "shared",
        "x_order": None,
        "series_specs": {},
        "reference_lines": [],
        "layout": "overlay",
    }
    assert payload.unit is None
    assert list(dict.fromkeys(out["indicator"])) == [i[1] for i in INDICATORS]
    assert list(out["network"][:4]) == f.networks
    assert payload.reference == f.networks[0]


@group_of("scenarios", "scorecard")
def test_change_is_the_percent_against_the_reference(
    stats_fixtures: FixtureStore, sweep_card: ChartPayload
) -> None:
    f = stats_fixtures.get("scenarios")
    out = frame(sweep_card)
    cost = out[out["indicator"] == "System cost"].reset_index(drop=True)
    assert pd.isna(cost["change"][0])
    expected = (cost["value"] - cost["value"][0]) / cost["value"][0] * 100
    assert cost["change"][1:].to_numpy() == pytest.approx(expected[1:].to_numpy())
    explicit = frame(
        scorecard(f.networks, f.records, query={"reference": f.networks[1]})
    )
    cost = explicit[explicit["indicator"] == "System cost"].reset_index(drop=True)
    assert pd.isna(cost["change"][1])
    assert cost["change"][0] == pytest.approx(
        (cost["value"][0] - cost["value"][1]) / cost["value"][1] * 100
    )


@group_of("scenarios", "scorecard")
def test_an_indicator_measured_on_one_member_is_dropped(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("scenarios")
    c = stats_fixtures.get("ac_dc_meshed")  # no hydrogen is made there
    ids = [f.networks[0], c.networks[0]]
    payload = scorecard(ids, [f.records[0], c.records[0]])
    shown = set(frame(payload)["indicator"])
    assert "Hydrogen production" not in shown
    assert "System cost" in shown
    assert any("Hydrogen production dropped" in n for n in payload.notes)


@group_of("scenarios", "scorecard")
def test_no_indicator_left_is_refused(stats_fixtures: FixtureStore) -> None:
    """Every indicator measured on the first member only leaves none to draw."""
    f = stats_fixtures.get("scenarios")
    readers = compare_scorecard._READERS
    saved = dict(readers)
    for key, _, _ in INDICATORS:
        readers[key] = lambda m: _Reading(1.0 if m.id == f.networks[0] else None)
    try:
        with pytest.raises(
            UnprocessableError, match="no indicator measures two or more"
        ):
            scorecard(f.networks, f.records)
    finally:
        readers.update(saved)


def _with_transport(price: float, path: Path) -> Path:
    """The sector network plus an AC `DC` link and an `H2 pipeline` carrying a load."""
    n: pypsa.Network = sector_network(price)
    n.add("Carrier", ["DC", "H2 pipeline"])
    n.add("Bus", "elec east", carrier="AC")
    n.add("Load", "east load", bus="elec east", p_set=5.0)
    n.add(
        "Link",
        "dc east",
        bus0="elec north",
        bus1="elec east",
        p_nom=100.0,
        p_min_pu=-1.0,
        carrier="DC",
    )
    n.add("Bus", "H2 far", carrier="H2")
    n.add("Load", "H2 far load", bus="H2 far", p_set=1.0)
    n.add(
        "Link",
        "h2 pipe",
        bus0="H2 node",
        bus1="H2 far",
        p_nom=100.0,
        carrier="H2 pipeline",
    )
    write_network_record(solved(n), path)
    return path


def _supply(record: Path, bus_carrier: str) -> pd.Series:
    query = StatisticsQuery(
        metric="supply",
        networks=["a"],
        groupby=["carrier"],
        filters={"bus_carrier": bus_carrier, "components": ["Generator", "Link"]},
    )
    return compute_statistics(query, [record]).frame.groupby("carrier")["value"].sum()


def test_a_same_carrier_link_is_no_production(tmp_path: Path) -> None:
    records = [_with_transport(p, tmp_path / str(p)) for p in (0, 150)]
    out = frame(scorecard(["a", "b"], records))
    elec = _supply(records[0], "AC")
    h2 = _supply(records[0], "H2")
    assert elec["DC"] > 0
    assert elec["nuclear"] > 0  # in the total, but not renewable
    assert h2["H2 pipeline"] > 0  # the engine counts the delivered end
    share = out[out["indicator"] == "Renewable share of electricity"]
    expected = elec[["onwind", "solar"]].sum() / elec.drop("DC").sum() * 100
    assert share["value"].iloc[0] == pytest.approx(expected)
    hydrogen = out[out["indicator"] == "Hydrogen production"]
    assert hydrogen["value"].iloc[0] == pytest.approx(h2.drop("H2 pipeline").sum())


def _with_reservoir(inflow: float | list[float], path: Path) -> Path:
    """10 MW wind, 80 MW reservoir hydro and 10 MW gas on average, plus cycling storage.

    The load alternates around that mean, so the storage without inflow has to cycle.
    """
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2030-01-01", periods=4, freq="h"))
    n.add("Carrier", ["AC", "wind", "hydro", "PHS", "battery"])
    n.add("Carrier", "gas", co2_emissions=0.2)
    n.add("Bus", "bus", carrier="AC")
    n.add("Load", "load", bus="bus", p_set=[90.0, 110.0, 90.0, 110.0])
    n.add("Generator", "wind", bus="bus", carrier="wind", p_nom=20, p_max_pu=[0.5] * 4)
    n.add("Generator", "gas", bus="bus", carrier="gas", p_nom=10, marginal_cost=50)
    n.add(
        "StorageUnit",
        "reservoir",
        bus="bus",
        carrier="hydro",
        p_nom=80,
        max_hours=6,
        p_min_pu=0,
        inflow=inflow,
    )
    for name in ("PHS", "battery"):
        n.add("StorageUnit", name, bus="bus", carrier=name, p_nom=5, max_hours=6)
    write_network_record(solved(n), path)
    return path


@pytest.mark.parametrize(
    "inflow",
    [80.0, [80.0] * 4, [90.0, 70.0, 90.0, 70.0]],
    ids=["scalar", "constant-series", "varying-series"],
)
def test_reservoir_hydro_counts_as_renewable(
    inflow: float | list[float], tmp_path: Path
) -> None:
    records = [_with_reservoir(inflow, tmp_path / name) for name in ("a", "b")]
    out = frame(scorecard(["a", "b"], records))
    share = out[out["indicator"] == "Renewable share of electricity"]
    assert share["value"].tolist() == pytest.approx([90.0, 90.0])


def test_a_pumping_reservoir_counts_its_net_output(tmp_path: Path) -> None:
    """The reservoir stores the 5 MWh wind surplus of the first hour."""
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2030-01-01", periods=4, freq="h"))
    n.add("Carrier", ["AC", "wind", "hydro"])
    n.add("Carrier", "gas", co2_emissions=0.2)
    n.add("Bus", "bus", carrier="AC")
    n.add("Load", "load", bus="bus", p_set=[90.0, 110.0, 90.0, 110.0])
    wind = [0.95, 0.1, 0.1, 0.1]
    n.add("Generator", "wind", bus="bus", carrier="wind", p_nom=100, p_max_pu=wind)
    n.add("Generator", "gas", bus="bus", carrier="gas", p_nom=100, marginal_cost=50)
    n.add(
        "StorageUnit",
        "reservoir",
        bus="bus",
        carrier="hydro",
        p_nom=80,
        max_hours=6,
        inflow=40.0,
    )
    write_network_record(solved(n), tmp_path / "a")
    out = frame(scorecard(["a", "b"], [tmp_path / "a"] * 2))
    share = out[out["indicator"] == "Renewable share of electricity"]
    # 125 MWh wind and 160 MWh inflow of a 400 MWh load
    assert share["value"].tolist() == pytest.approx([71.25, 71.25])


def _mwh(out: pd.DataFrame, indicator: str) -> list[float]:
    """An energy row's values in MWh, whatever unit the row states."""
    row = out[out["indicator"] == indicator]
    factors = {"MWh": 1, "GWh": 1e3, "TWh": 1e6, "PWh": 1e9}
    return [v * factors[u] for v, u in zip(row["value"], row["unit"], strict=True)]


@pytest.mark.parametrize(
    ("stores", "expected", "notes"),
    [
        ({"co2": float("inf"), "gas": 500.0, "H2": 50.0}, 550.0, []),
        (
            {"gas": float("inf"), "H2": 50.0},
            50.0,
            ["Storage energy capacity: gas has no limit and is left out"],
        ),
        (
            {"gas": [float("inf"), 500.0], "H2": 50.0},
            550.0,
            ["Storage energy capacity: part of gas has no limit and is left out"],
        ),
    ],
    ids=["co2", "gas", "part-of-gas"],
)
def test_storage_sums_the_stores_with_a_limit(
    tmp_path: Path, stores: dict[str, Any], expected: float, notes: list[str]
) -> None:
    records = [stores_record(tmp_path / name, **stores) for name in ("a", "b")]
    payload = scorecard(["a", "b"], records)
    assert _mwh(frame(payload), "Storage energy capacity") == [expected, expected]
    assert [n for n in payload.notes if "limit" in n] == notes


def test_a_member_with_only_an_unlimited_store_has_no_storage_value(
    tmp_path: Path,
) -> None:
    records = [
        stores_record(tmp_path / "a", gas=500.0),
        stores_record(tmp_path / "b", gas=float("inf")),
        stores_record(tmp_path / "c", gas=800.0),
    ]
    payload = scorecard(["a", "b", "c"], records)
    out = frame(payload)
    storage = out[out["indicator"] == "Storage energy capacity"]
    assert list(storage["network"]) == ["a", "c"]
    note = "Storage energy capacity: b: gas has no limit and is left out"
    assert note in payload.notes


def test_totals_without_the_same_stores_have_no_change(tmp_path: Path) -> None:
    records = [
        stores_record(tmp_path / "a", gas=500.0, H2=50.0),
        stores_record(tmp_path / "b", gas=float("inf"), H2=50.0),
        stores_record(tmp_path / "c", gas=500.0, H2=600.0),
    ]
    out = frame(scorecard(["a", "b", "c"], records))
    storage = out[out["indicator"] == "Storage energy capacity"]
    changes = dict(zip(storage["network"], storage["change"], strict=True))
    assert pd.isna(changes["b"])
    assert changes["c"] == pytest.approx(100.0)
    assert _mwh(out, "Storage energy capacity") == [550.0, 50.0, 1100.0]


def test_curtailment_counts_generators_only(tmp_path: Path) -> None:
    record = charger_record(tmp_path / "a")
    out = frame(scorecard(["a", "b"], [record, record]))
    assert _mwh(out, "Curtailment") == pytest.approx([96.0, 96.0])


@group_of("eur_validator", "scorecard")
def test_a_real_sector_network_reads_sensibly(stats_fixtures: FixtureStore) -> None:
    [record] = stats_fixtures.get("eur_validator").records
    out = frame(scorecard(["a", "b"], [record, record]))
    storage = _mwh(out, "Storage energy capacity")
    curtailed = _mwh(out, "Curtailment")
    assert len(storage) == len(curtailed) == 2
    assert all(1e9 < v < 3e9 for v in storage)
    assert all(50e6 < v < 150e6 for v in curtailed)
