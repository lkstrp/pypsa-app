"""The map source catalog (`network_map_sources`), built on the record door's
manifest metadata."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pandas as pd
import pypsa
import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.project_networks import router as networks_router
from pypsa_app.backend.services.map import catalog as map_catalog
from pypsa_app.backend.services.map.catalog import (
    BRANCH_COMPONENTS,
    EXCLUDED_METRICS,
    _attribute_entry,
    metric_targets,
    network_map_sources,
    statistic_query,
)
from pypsa_app.backend.services.map.values import parse_source
from pypsa_app.backend.workdir.record import write_network_record
from recordstats import (
    METRICS,
    RecordReader,
    ResolvedAttribute,
    open_record,
)
from tests.backend.services.map.helpers import (
    _catalog_network,
    solved_dispatch,
)
from tests.recordstats.networks import timed_network
from tests.support.networks import solved
from tests.support.record_copies import recorded_copy

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import APIRouter, FastAPI


# --- catalog section: network_map_sources -----------------------------------


# One worker writes the records.
pytestmark = pytest.mark.xdist_group("map_records")


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((networks_router, "/projects"),)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        pytest.param(
            "country",
            {"location": "static", "dtype": "categorical", "unit": None},
            id="country-is-categorical-static-without-a-unit",
        ),
        pytest.param(
            "v_nom",
            {"dtype": "numeric", "signed": False},
            id="static-column-without-negatives-is-unsigned",
        ),
    ],
)
def test_a_bus_static_column_is_described(
    record_path: Path, name: str, expected: dict[str, object]
) -> None:
    sources = network_map_sources(record_path, None)
    entry = next(e for e in sources.attributes["Bus"] if e.name == name)

    assert {key: getattr(entry, key) for key in expected} == expected


def test_the_bus_topology_attribute_never_appears_as_a_column(
    record_path: Path,
) -> None:
    sources = network_map_sources(record_path, None)
    names = {entry.name for entry in sources.attributes["Line"]}

    assert "bus" not in names


def test_an_unsolved_record_reports_no_output_columns(record_path: Path) -> None:
    sources = network_map_sources(record_path, None)

    for entries in sources.attributes.values():
        assert all(entry.location != "output" for entry in entries)


def _expected(target: str) -> list[str]:
    return [
        m for m in METRICS if m not in EXCLUDED_METRICS and target in metric_targets(m)
    ]


def test_a_solved_records_statistics_follow_the_metric_targets(
    dispatch_record_path: Path,
) -> None:
    sources = network_map_sources(dispatch_record_path, None)

    assert [e.name for e in sources.statistics["bus"]] == _expected("bus")
    assert [e.name for e in sources.statistics["branch"]] == _expected("branch")
    assert set(type(sources).model_fields) == {"statistics", "attributes"}


def test_transmission_is_branch_only_and_prices_and_nominal_capacity_are_absent(
    dispatch_record_path: Path,
) -> None:
    sources = network_map_sources(dispatch_record_path, None)
    bus = {e.name for e in sources.statistics["bus"]}
    branch = {e.name for e in sources.statistics["branch"]}

    assert "transmission" in branch
    assert "transmission" not in bus
    assert not {"prices", "nominal_capacity"} & (bus | branch)
    assert not EXCLUDED_METRICS & (bus | branch)


def test_an_unsolved_record_lists_the_input_statistics_for_both_targets(
    record_path: Path,
) -> None:
    sources = network_map_sources(record_path, None)

    for target in ("bus", "branch"):
        names = [e.name for e in sources.statistics[target]]
        assert "installed_capacity" in names
        assert "installed_capex" in names
        assert "optimal_capacity" not in names
        assert "energy_balance" not in names


def test_the_branch_target_and_scope_follow_the_metric_scope() -> None:
    assert metric_targets("transmission") == {"branch"}
    assert metric_targets("prices") == frozenset()
    assert metric_targets("installed_capacity") == {"bus", "branch"}
    assert set(BRANCH_COMPONENTS) == {"Line", "Link", "Transformer"}


def test_energy_balance_reports_the_chosen_carriers_bus_unit(tmp_path: Path) -> None:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Carrier", ["H2", "AC"])
    n.add("Bus", "h0", carrier="H2", unit="MWh_H2")
    n.add("Bus", "a0", carrier="AC")
    n.add("Generator", "g0", bus="h0", p_nom=1.0, carrier="H2", marginal_cost=1.0)
    n.add("Load", "l0", bus="h0", p_set=0.5)
    path = tmp_path / "h2-record"
    write_network_record(solved(n), path)

    sources = network_map_sources(path, "H2")
    entries = {e.name: e for e in sources.statistics["bus"]}
    branch = {e.name: e for e in sources.statistics["branch"]}

    assert entries["energy_balance"].unit == "MWh_H2"
    assert branch["transmission"].unit is None


def test_aggregation_follows_additivity_and_time_axis(
    dispatch_record_path: Path,
) -> None:
    sources = network_map_sources(dispatch_record_path, None)
    entries = {e.name: e for e in sources.statistics["bus"]}

    assert entries["capacity_factor"].aggregation == "mean"
    assert entries["capacity_factor"].time_varying is True
    assert entries["energy_balance"].aggregation == "sum"
    assert entries["energy_balance"].signed is True
    assert entries["installed_capacity"].aggregation is None
    assert entries["installed_capacity"].time_varying is False


def test_a_record_with_no_bus_carrier_has_no_statistics(tmp_path: Path) -> None:
    n = timed_network()
    path = tmp_path / "empty-record"
    write_network_record(n, path)

    sources = network_map_sources(path, None)

    assert sources.statistics == {"bus": [], "branch": []}


def test_statistic_query_builds_the_one_query() -> None:
    bus = statistic_query("energy_balance", "bus", "AC", step="all", is_datetime=True)
    assert bus.groupby == ["bus", "carrier"]
    assert bus.step is None
    assert bus.window is None
    assert bus.filters.bus_carrier == "AC"
    assert bus.networks == ["record"]

    start = datetime(2024, 1, 1, tzinfo=UTC)
    windowed = statistic_query(
        "energy_balance", "branch", "AC", step="D", start=start, is_datetime=True
    )
    assert windowed.groupby == ["name"]
    assert windowed.step == "D"
    assert windowed.window is not None
    assert windowed.filters.components == list(BRANCH_COMPONENTS)
    assert windowed.filters.at_port == 0
    assert windowed.drop_zero is False

    static = statistic_query(
        "installed_capacity", "bus", "AC", step="D", start=start, is_datetime=True
    )
    assert static.step is None
    assert static.window is None
    assert (
        statistic_query(
            "energy_balance", "bus", "AC", start=start, is_datetime=False
        ).window
        is None
    )


def test_columns_are_sorted_by_name(record_path: Path) -> None:
    sources = network_map_sources(record_path, None)
    names = [e.name for e in sources.attributes["Bus"]]

    assert names == sorted(names)


def test_a_timestamp_static_column_is_categorical_not_numeric(tmp_path: Path) -> None:
    """A DuckDB type outside the numeric whitelist (here `TIMESTAMP`) must read
    as categorical - a blacklist keying off `{VARCHAR, BOOLEAN}` would instead
    call it numeric, MIN-scan it, and hand back a nonsense `clean_float` default.
    """
    n = _catalog_network()
    n.buses["commissioned"] = pd.to_datetime(["2020-01-01", "2021-01-01"])
    path = tmp_path / "record"
    write_network_record(n, path)

    sources = network_map_sources(path, None)

    entry = next(e for e in sources.attributes["Bus"] if e.name == "commissioned")
    assert entry.dtype == "categorical"
    assert entry.signed is False


def test_a_static_column_name_needing_quoting_does_not_break_the_catalog(
    tmp_path: Path,
) -> None:
    """A custom column named for a DuckDB reserved word (`order`) is quoted."""
    n = _catalog_network()
    n.lines["order"] = [-1.0]
    path = tmp_path / "record"
    write_network_record(n, path)

    sources = network_map_sources(path, None)  # must not raise

    names = {e.name for e in sources.attributes["Line"]}
    assert "order" in names
    entry = next(e for e in sources.attributes["Line"] if e.name == "order")
    # The quoted MIN scan still catches a genuine negative value.
    assert entry.signed is True


def _static_attribute(default: float) -> ResolvedAttribute:
    return ResolvedAttribute(
        location="static",
        dtype="numeric",
        unit=None,
        default=default,
        time_varying=False,
        connection=False,
        aggregation="mean",
    )


def test_a_negative_default_alone_marks_a_static_source_signed() -> None:
    """The default alone marks a source signed when every held value is non-negative."""
    entry = _attribute_entry("Bus", "x", _static_attribute(-1.0), 5.0)

    assert entry.signed is True


def test_a_non_negative_default_and_value_leaves_a_static_source_unsigned() -> None:
    entry = _attribute_entry("Bus", "x", _static_attribute(0.0), 5.0)

    assert entry.signed is False


def test_the_dispatch_record_marks_exactly_these_attributes_signed(
    dispatch_record_path: Path,
) -> None:
    sources = network_map_sources(dispatch_record_path, None)
    signed = {
        component: [e.name for e in entries if e.signed]
        for component, entries in sources.attributes.items()
    }

    assert {c: len(e) for c, e in sources.attributes.items()} == {
        "Bus": 13,
        "Line": 32,
        "Link": 44,
    }
    assert signed == {
        "Bus": ["v_ang"],
        "Line": ["p0", "v_ang_min"],
        "Link": ["p", "p0", "p_min_pu"],
    }


def test_the_catalog_never_reads_the_range_of_a_static_attribute(
    dispatch_record_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    read: list[tuple[str, str]] = []
    original = RecordReader.attribute_range

    def _spy(
        self: RecordReader, component: str, attribute: str
    ) -> tuple[float | None, float | None]:
        read.append((component, attribute))
        return original(self, component, attribute)

    monkeypatch.setattr(RecordReader, "attribute_range", _spy)

    sources = network_map_sources(dispatch_record_path, None)

    static = {
        (component, e.name)
        for component, entries in sources.attributes.items()
        for e in entries
        if e.location == "static"
    }
    assert read
    assert not static & set(read)


@pytest.mark.parametrize(
    ("over", "status"),
    [pytest.param(0, 200, id="at-the-limit"), pytest.param(1, 422, id="over-it")],
)
def test_a_component_is_refused_only_over_the_attribute_limit(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, over: int, status: int
) -> None:
    record = recorded_copy(solved_dispatch)
    # Link carries the most attributes of the dispatch record.
    monkeypatch.setattr(map_catalog, "MAX_ATTRIBUTES", 44 - over)

    res = record.get(TestClient(app), "map/sources")

    assert res.status_code == status, res.text
    if over:
        assert res.json()["detail"] == (
            "Link has 44 attributes, over the map's limit of 43"
        )


def test_marginal_price_is_a_mean_time_varying_output_source(
    dispatch_record_path: Path,
) -> None:
    sources = network_map_sources(dispatch_record_path, None)
    entry = next(e for e in sources.attributes["Bus"] if e.name == "marginal_price")

    assert entry.location == "output"
    assert entry.unit == "currency/MWh"
    assert entry.aggregation == "mean"
    assert entry.time_varying is True


def test_negative_dispatch_marks_the_link_power_output_signed(
    dispatch_record_path: Path,
) -> None:
    # The record holds no bus-level `p` (it is the sum over the attached ports).
    sources = network_map_sources(dispatch_record_path, None)
    entry = next(e for e in sources.attributes["Link"] if e.name == "p")

    assert entry.signed is True


def test_a_link_pinned_to_a_negative_p_min_pu_is_signed(
    dispatch_record_path: Path,
) -> None:
    sources = network_map_sources(dispatch_record_path, None)
    entry = next(e for e in sources.attributes["Link"] if e.name == "p_min_pu")

    assert entry.signed is True


def test_a_non_numeric_attribute_is_a_categorical_static_source_never_an_output(
    dispatch_record_path: Path,
) -> None:
    sources = network_map_sources(dispatch_record_path, None)
    with open_record(dispatch_record_path) as reader:
        # The record's results are all numeric, so a non-numeric attribute
        # can only be an input column of the static frame.
        assert reader.static_columns("Bus")["carrier"] == "VARCHAR"
        assert "carrier" not in reader.outputs

    entry = next(e for e in sources.attributes["Bus"] if e.name == "carrier")
    assert entry.dtype == "categorical"
    assert entry.location == "static"


def test_every_catalog_entry_carries_its_kind_and_values_ref(
    dispatch_record_path: Path,
) -> None:
    sources = network_map_sources(dispatch_record_path, None)

    for entries in sources.statistics.values():
        assert entries
        for entry in entries:
            assert entry.kind == "statistic"
            assert entry.ref == f"s:{entry.name}"
            assert parse_source(entry.ref) == ("statistic", entry.name)
    for component, entries in sources.attributes.items():
        assert entries
        for entry in entries:
            assert entry.kind == "attribute"
            assert entry.ref == f"a:{component}.{entry.name}"
            assert parse_source(entry.ref) == ("attribute", component, entry.name)
