"""The `dispatch` source on the `model_energy` fixture."""

from __future__ import annotations

import math
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pandas as pd
import pypsa
import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import ReferenceLine, TableData
from pypsa_app.backend.services.charts.registry import SOURCES
from pypsa_app.backend.workdir.record import write_network_record
from recordstats import StatisticsFilters, StatisticsQuery, compute_statistics
from tests.backend.services.charts.helpers import per_fixture, render_payload
from tests.recordstats.fixtures import group_of
from tests.recordstats.networks import dispatch_network

if TYPE_CHECKING:
    from tests.recordstats.fixtures import FixtureStore

E2E_FIXTURES = Path(__file__).resolve().parents[4] / "e2e" / "fixtures"
WEEK = {"start": "2019-01-01T00:00:00", "end": "2019-01-08T00:00:00"}
BATTERY = "battery storage"
HYDROGEN = "hydrogen storage"


class Drawn:
    """A dispatch table read back as one list per series."""

    def __init__(self, data: TableData) -> None:
        self.data = data
        self.encoding = data.encoding
        self.snapshots: list[str] = []
        self.by_series: dict[str, list[float | None]] = {}
        for stamp, series, value in data.rows:
            if series not in self.by_series:
                self.by_series[str(series)] = []
            if not self.snapshots or self.snapshots[-1] != stamp:
                self.snapshots.append(str(stamp))
            self.by_series[str(series)].append(value)

    def line(self, series: str) -> ReferenceLine:
        return next(
            line for line in self.encoding.reference_lines if line.series == series
        )


def draw(
    store: FixtureStore,
    fixture: str = "model_energy",
    form: str = "storage",
    **query: Any,
) -> tuple[Drawn, list[str]]:
    f = store.get(fixture)
    payload = render_payload("dispatch", query, f.records, f.networks, form)
    assert isinstance(payload.data, TableData)
    return Drawn(payload.data), payload.notes


def capacity(
    store: FixtureStore, carrier: str, components: list[str], **options: Any
) -> float:
    f = store.get("model_energy")
    query = StatisticsQuery(
        metric="optimal_capacity",
        networks=f.networks,
        groupby=["carrier"],
        filters=StatisticsFilters(carrier=carrier, components=components),
        **options,
    )
    return float(compute_statistics(query, f.records).frame["value"].sum())


def test_registered() -> None:
    assert SOURCES["dispatch"].name == "dispatch"


@group_of("model_energy")
def test_storage_is_a_table_of_three_series(stats_fixtures: FixtureStore) -> None:
    data, _ = draw(stats_fixtures, carrier=BATTERY)
    assert data.data.columns == ["snapshot", "series", "value"]
    enc = data.encoding
    assert (enc.x, enc.series, enc.time) == ("snapshot", "series", True)
    assert list(data.by_series) == ["Discharge", "Charge", "State of charge"]
    assert {n: (s.axis, s.unit, s.carrier) for n, s in enc.series_specs.items()} == {
        "Discharge": ("primary", "MW", BATTERY),
        "Charge": ("primary", "MW", BATTERY),
        "State of charge": ("secondary", "MWh", BATTERY),
    }
    assert len(data.data.rows) == 2920 * 3


@group_of("model_energy")
def test_storage_reference_lines(stats_fixtures: FixtureStore) -> None:
    data, _ = draw(stats_fixtures, carrier=BATTERY)
    power = capacity(stats_fixtures, BATTERY, ["StorageUnit"])
    energy = capacity(stats_fixtures, BATTERY, ["Store", "StorageUnit"], storage=True)
    lines = data.encoding.reference_lines
    assert [(r.value, r.axis, r.series) for r in lines] == [
        (pytest.approx(power), "primary", "Discharge"),
        (pytest.approx(-power), "primary", "Discharge"),
        (pytest.approx(energy), "secondary", "State of charge"),
    ]
    assert [r.label for r in lines] == ["+14.9 GW", "\u221214.9 GW", "44.6 GWh"]


@group_of("model_energy")
def test_extendable_storage_unit_lines_read_the_optimal_power(
    stats_fixtures: FixtureStore,
) -> None:
    data, _ = draw(stats_fixtures, carrier=BATTERY)
    units = stats_fixtures.get("model_energy").members[0].network.storage_units
    unit = units[units["carrier"] == BATTERY]
    assert unit["p_nom_extendable"].all()
    assert (unit["p_nom"] == 0).all()
    optimal = float(unit["p_nom_opt"].sum())
    assert optimal > 0
    lines = [
        (r.value, r.series, r.axis)
        for r in data.encoding.reference_lines
        if r.axis == "primary"
    ]
    assert lines == [
        (pytest.approx(optimal), "Discharge", "primary"),
        (pytest.approx(-optimal), "Discharge", "primary"),
    ]


@group_of("model_energy")
def test_rows_are_ordered_by_snapshot_then_series(
    stats_fixtures: FixtureStore,
) -> None:
    data, _ = draw(stats_fixtures, carrier=BATTERY, window=WEEK)
    rows = data.data.rows
    assert [r[1] for r in rows[:6]] == ["Discharge", "Charge", "State of charge"] * 2
    stamps = [r[0] for r in rows]
    assert stamps == sorted(stamps)


@group_of("model_energy")
def test_storage_pick_is_the_one_that_cycles_most(stats_fixtures: FixtureStore) -> None:
    data, notes = draw(stats_fixtures)
    assert data.encoding.series_specs["Discharge"].carrier == HYDROGEN
    assert data.encoding.layout == "stacked"
    assert (
        f"carrier: {HYDROGEN}, the one of 2 that cycles the most; "
        "set carrier to draw another"
    ) in notes


def generation(
    store: FixtureStore, **query: Any
) -> tuple[dict[str, dict[str, float]], list[str]]:
    """The generator form without a carrier as `{carrier: {stamp: value}}`."""
    data, notes = draw(store, form="generator", **query)
    assert data.data.columns == ["snapshot", "carrier", "value"]
    assert (data.encoding.x, data.encoding.series) == ("snapshot", "carrier")
    bands: dict[str, dict[str, float]] = {}
    for stamp, carrier, value in data.data.rows:
        bands.setdefault(str(carrier), {})[str(stamp)] = float(value)
    return bands, notes


@group_of("model_energy")
def test_generators_draw_what_feeds_the_power_buses_by_technology(
    stats_fixtures: FixtureStore,
) -> None:
    bands, notes = generation(stats_fixtures)
    # the hydrogen turbine brings energy into the power sector; the battery,
    # the electrolyser and the load only take it or pass it around
    assert set(bands) == {"wind", "solar", "turbine", "load shedding"}
    assert notes[0].startswith(
        "what feeds the power buses, by technology: wind 63.8%, solar 31.4%, "
        "turbine 4.74% of the total"
    )
    # a year of 3-hourly snapshots is past what an area shows: daily means
    assert "daily means" in notes
    assert {len(band) for band in bands.values()} == {365}
    assert not any(n.startswith("carrier:") for n in notes)


@group_of("model_energy")
def test_generation_keeps_snapshots_in_a_short_window(
    stats_fixtures: FixtureStore,
) -> None:
    bands, notes = generation(stats_fixtures, window=WEEK)
    assert "daily means" not in notes
    f = stats_fixtures.get("model_energy")
    n = f.members[0].network
    # the window ends before its last stamp
    week = n.generators_t.p.loc[WEEK["start"] : WEEK["end"]].iloc[:-1]
    wind = bands["wind"]
    assert len(wind) == len(week)
    assert list(wind.values()) == pytest.approx(week["wind"].tolist())


@group_of("model_energy")
def test_generation_takes_an_aware_window(stats_fixtures: FixtureStore) -> None:
    aware = {k: f"{v}Z" for k, v in WEEK.items()}
    assert generation(stats_fixtures, window=aware) == generation(
        stats_fixtures, window=WEEK
    )


@group_of("model_energy")
def test_generation_bands_run_from_steady_to_variable(
    stats_fixtures: FixtureStore,
) -> None:
    bands, _ = generation(stats_fixtures)

    def spread(band: dict[str, float]) -> float:
        values = list(band.values())
        mean = sum(values) / len(values)
        return math.sqrt(sum((v - mean) ** 2 for v in values) / len(values)) / mean

    spreads = [spread(band) for band in bands.values()]
    assert spreads == sorted(spreads)


@group_of("model_energy")
@pytest.mark.parametrize(
    ("form", "query", "layout"),
    [
        ("storage", {}, "stacked"),
        ("storage", {"layout": "stacked"}, "stacked"),
        ("storage", {"layout": "single"}, "overlay"),
        ("generator", {}, "overlay"),
    ],
)
def test_layout_follows_the_query(
    stats_fixtures: FixtureStore, form: str, query: dict[str, str], layout: str
) -> None:
    data, _ = draw(stats_fixtures, form=form, **query)
    assert data.encoding.layout == layout


@group_of("model_energy")
@pytest.mark.parametrize("carrier", [BATTERY, HYDROGEN])
def test_power_signs_and_lengths(stats_fixtures: FixtureStore, carrier: str) -> None:
    data, _ = draw(stats_fixtures, carrier=carrier)
    assert len(data.snapshots) == 2920
    assert data.snapshots[0] == "2019-01-01T00:00:00"
    for series in data.by_series.values():
        assert len(series) == 2920
        assert all(v is None or math.isfinite(v) for v in series)
    assert all(v is None or v >= 0 for v in data.by_series["Discharge"])
    assert all(v is None or v <= 0 for v in data.by_series["Charge"])
    assert any(v for v in data.by_series["Discharge"])
    assert any(v for v in data.by_series["Charge"])


@group_of("model_energy")
@pytest.mark.parametrize(
    ("carrier", "frames", "column"),
    [
        (BATTERY, "storage_units_t", "state_of_charge"),
        (HYDROGEN, "stores_t", "e"),
    ],
)
def test_state_of_charge_is_the_component_sum(
    stats_fixtures: FixtureStore, carrier: str, frames: str, column: str
) -> None:
    data, _ = draw(stats_fixtures, carrier=carrier)
    n = stats_fixtures.get("model_energy").members[0].network
    expected = getattr(getattr(n, frames), column).sum(axis=1).tolist()
    assert data.by_series["State of charge"] == pytest.approx(expected)


@group_of("model_energy")
def test_store_carrier_has_energy_but_no_power_line(
    stats_fixtures: FixtureStore,
) -> None:
    data, _ = draw(stats_fixtures, carrier=HYDROGEN)
    lines = data.encoding.reference_lines
    assert [r.axis for r in lines] == ["secondary"]
    assert lines[0].value == pytest.approx(
        capacity(stats_fixtures, HYDROGEN, ["Store", "StorageUnit"], storage=True)
    )


@group_of("model_energy")
def test_generator_payload(stats_fixtures: FixtureStore) -> None:
    data, _ = draw(stats_fixtures, form="generator", carrier="wind")
    assert list(data.by_series) == ["Output"]
    assert len(data.data.rows) == 2920
    spec = data.encoding.series_specs["Output"]
    assert (spec.axis, spec.unit, spec.carrier) == ("primary", "MW", "wind")
    [line] = data.encoding.reference_lines
    assert line.value == pytest.approx(capacity(stats_fixtures, "wind", ["Generator"]))
    assert (line.axis, line.series, line.label) == (
        "primary",
        "Output",
        "capacity 32.5 GW",
    )
    n = stats_fixtures.get("model_energy").members[0].network
    expected = n.generators_t.p["wind"].tolist()
    assert data.by_series["Output"] == pytest.approx(expected)


@group_of("model_energy")
@pytest.mark.parametrize(
    ("form", "carrier", "series"),
    [("storage", BATTERY, 3), ("storage", HYDROGEN, 3), ("generator", "wind", 1)],
)
def test_window_cuts_every_series(
    stats_fixtures: FixtureStore, form: str, carrier: str, series: int
) -> None:
    data, _ = draw(stats_fixtures, form=form, carrier=carrier, window=WEEK)
    assert len(data.snapshots) == 56
    assert data.snapshots[-1] == "2019-01-07T21:00:00"
    assert len(data.data.rows) == 56 * series


@group_of("model_energy")
@pytest.mark.parametrize(
    ("carrier", "query", "note"),
    [
        (
            BATTERY,
            {},
            "14.9 GW power, 44.6 GWh energy, 365 days of 3-hourly dispatch",
        ),
        (HYDROGEN, {"window": WEEK}, "3.79 TWh energy, 7 days of 3-hourly dispatch"),
    ],
)
def test_storage_readout_note(
    stats_fixtures: FixtureStore, carrier: str, query: dict[str, Any], note: str
) -> None:
    _data, notes = draw(stats_fixtures, carrier=carrier, **query)
    assert notes == [note]


@group_of("model_energy")
def test_generator_readout_note(stats_fixtures: FixtureStore) -> None:
    data, notes = draw(stats_fixtures, form="generator", carrier="wind")
    output = data.by_series["Output"]
    capacity_value = data.encoding.reference_lines[0].value
    assert isinstance(capacity_value, float)
    mean = sum(v for v in output if v is not None) / len(output)
    share = mean / capacity_value * 100
    note = next(n for n in notes if n.startswith("wind ran at"))
    assert note == f"wind ran at {share:.3g}% of its 32.5 GW over 365 days"


@pytest.mark.parametrize(
    ("window", "note"),
    [
        pytest.param(None, "gas ran at 10% of its 100 MW over 0.833 days", id="all"),
        pytest.param(
            {"start": "2030-01-01T00:00:00", "end": "2030-01-01T03:00:00"},
            "gas ran at 18.2% of its 100 MW over 0.458 days",
            id="window",
        ),
    ],
)
def test_generator_readout_weights_snapshots_by_their_hours(
    tmp_path: Path, window: dict[str, str] | None, note: str
) -> None:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2030-01-01", periods=4, freq="h"))
    n.snapshot_weightings["generators"] = [1.0, 9.0, 1.0, 9.0]
    n.snapshot_weightings["stores"] = [1.0, 9.0, 1.0, 9.0]
    # off the other two, so a read of the wrong weighting shows
    n.snapshot_weightings["objective"] = 5.0
    n.add("Carrier", ["gas", "AC"])
    n.add("Bus", "b", carrier="AC")
    n.add("Generator", "g", bus="b", carrier="gas", p_nom=100, marginal_cost=10)
    n.add("Load", "l", bus="b", p_set=[100, 0, 100, 0])
    n.optimize(solver_name="highs", log_to_console=False)
    record = tmp_path / "n.record"
    write_network_record(n, record)
    query = {"carrier": "gas", "window": window}
    payload = render_payload("dispatch", query, [record], ["n"], "generator")
    assert payload.notes == [note]


def test_unsolved_record_is_refused(tmp_path: Path) -> None:
    path = tmp_path / uuid.uuid4().hex
    write_network_record(dispatch_network(), path)
    with pytest.raises(UnprocessableError, match="the network is not solved"):
        render_payload("dispatch", {}, [path], ["n"], "storage")


@pytest.mark.parametrize("fixture", per_fixture("multi_period", "stochastic_nominal"))
def test_non_flat_records_are_refused(
    stats_fixtures: FixtureStore, fixture: str
) -> None:
    with pytest.raises(
        UnprocessableError,
        match="dispatch draws single-period, deterministic networks only",
    ):
        draw(stats_fixtures, fixture=fixture)


@group_of("model_energy")
@pytest.mark.parametrize("carrier", ["nope", "wind"])
def test_a_non_storage_carrier_names_candidates(
    stats_fixtures: FixtureStore, carrier: str
) -> None:
    with pytest.raises(UnprocessableError) as raised:
        draw(stats_fixtures, carrier=carrier)
    assert str(raised.value) == (
        f"carrier '{carrier}' is not a storage carrier; "
        f"candidates: {BATTERY}, {HYDROGEN}"
    )


@group_of("model_energy")
def test_idle_window_is_refused(stats_fixtures: FixtureStore) -> None:
    night = {"start": "2019-01-01T00:00:00", "end": "2019-01-01T06:00:00"}
    with pytest.raises(UnprocessableError, match="carrier 'solar' never operates"):
        draw(stats_fixtures, form="generator", carrier="solar", window=night)


def test_a_generator_without_a_carrier_is_named_unassigned(tmp_path: Path) -> None:
    n = pypsa.Network(E2E_FIXTURES / "network-solved.nc")
    n.add("Carrier", "demand")
    n.generators.loc["south gas", "carrier"] = ""
    n.loads["carrier"] = "demand"
    n.lines["carrier"] = "AC"
    record = tmp_path / "net.record"
    write_network_record(n, record)
    payload = render_payload("dispatch", {}, [record], ["n"], "generator")
    assert isinstance(payload.data, TableData)
    at = payload.data.columns.index("carrier")
    assert {row[at] for row in payload.data.rows} == {"wind", "unassigned"}


def test_a_load_without_a_carrier_hides_no_generator_without_one(
    tmp_path: Path,
) -> None:
    n = pypsa.Network(E2E_FIXTURES / "network-solved.nc")
    n.generators.loc["north wind", "carrier"] = ""
    assert set(n.loads["carrier"]) == {""}
    record = tmp_path / "net.record"
    write_network_record(n, record)
    payload = render_payload("dispatch", {}, [record], ["n"], "generator")
    assert isinstance(payload.data, TableData)
    carrier, value = (payload.data.columns.index(c) for c in ("carrier", "value"))
    energy: dict[str, float] = {}
    for row in payload.data.rows:
        energy[row[carrier]] = energy.get(row[carrier], 0.0) + row[value]
    assert energy == pytest.approx({"unassigned": 660.0, "gas": 165.0})
    assert "unassigned 80%, gas 20% of the total" in payload.notes[0]
