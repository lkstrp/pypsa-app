"""The component table endpoint: one page of a component's static attributes.

Asserted through HTTP, because the page is a read of the stored record and the
route is the only thing that knows how to ask for one. The network is written
as a record directly rather than uploaded, so a slow import flow does not sit
between the assertion and what it is about.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import pandas as pd
import pypsa
import pytest
from datarecord.tools.pypsa import PyPSA
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.project_networks import router as networks_router
from tests.support.networks import RecordedNetwork, solved
from tests.support.record_copies import recorded_copy

if TYPE_CHECKING:
    from collections.abc import Callable

    import httpx
    from fastapi import APIRouter, FastAPI

BUS_COUNT = 12
DC_BUS_COUNT = 6
GENERATOR_COUNT = 4


# One worker writes the records.
pytestmark = pytest.mark.xdist_group("component_tables")


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((networks_router, "/projects"),)


def _network() -> pypsa.Network:
    """Two component types, one with more rows than a page holds.

    Distinct `v_nom` values, so sorting and paging have something unambiguous
    to say.
    """
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=3, freq="h"))
    n.add("Carrier", ["AC", "DC", "wind"])
    for i in range(BUS_COUNT):
        n.add("Bus", f"b{i:02d}", carrier="AC" if i % 2 == 0 else "DC", v_nom=380 + i)
    # A column PyPSA does not know.
    n.buses["rank"] = range(BUS_COUNT)
    n.add(
        "Generator",
        [f"g{i}" for i in range(GENERATOR_COUNT)],
        bus="b00",
        carrier="wind",
        p_nom=[10.0, 20.0, 30.0, 40.0],
    )
    return n


@dataclass(frozen=True)
class Tables:
    """The component endpoint of one network, as the client sees it."""

    client: TestClient
    record: RecordedNetwork

    def get(self, component: str, **params: Any) -> httpx.Response:
        return self.record.get(self.client, f"components/{component}", **params)

    def page(self, component: str, **params: Any) -> dict[str, Any]:
        res = self.get(component, **params)
        assert res.status_code == 200, res.text
        return res.json()


@pytest.fixture
def tables(app: FastAPI) -> Tables:
    """One network, stored as a record, reachable through the routes."""
    return Tables(TestClient(app), recorded_copy(_network))


def test_the_default_page_carries_the_whole_table_shape(tables: Tables) -> None:
    body = tables.page("Bus")

    assert body["component"] == "Bus"
    assert body["total"] == BUS_COUNT
    assert body["offset"] == 0
    assert body["limit"] == 100
    assert len(body["index"]) == BUS_COUNT
    assert body["index"][0] == "b00"
    assert all(len(row) == len(body["columns"]) for row in body["data"])
    assert set(body["dtypes"]) == set(body["columns"])
    assert "v_nom" in body["columns"]
    assert body["dtypes"]["v_nom"].startswith("float")
    # The name is the index, and the rest is how the record files itself.
    assert not {"name", "scenario", "order_key"} & set(body["columns"])


def test_a_second_component_type_reads_from_the_same_record(tables: Tables) -> None:
    body = tables.page("Generator")

    assert body["total"] == GENERATOR_COUNT
    assert body["index"] == [f"g{i}" for i in range(GENERATOR_COUNT)]
    assert body["dtypes"]["p_nom_extendable"] == "bool"


def test_offset_and_limit_walk_the_table_without_overlap(tables: Tables) -> None:
    pages = [
        tables.page("Bus", offset=offset, limit=5, sort_by="v_nom")["index"]
        for offset in (0, 5, 10)
    ]

    assert [len(p) for p in pages] == [5, 5, 2]
    walked = [name for one_page in pages for name in one_page]
    assert walked == [f"b{i:02d}" for i in range(BUS_COUNT)]

    past_the_end = tables.page("Bus", offset=BUS_COUNT + 5)
    assert past_the_end["data"] == []
    assert past_the_end["index"] == []
    assert past_the_end["total"] == BUS_COUNT


def test_sorting_runs_both_ways_on_a_real_column_and_ignores_a_missing_one(
    tables: Tables,
) -> None:
    unsorted = tables.page("Bus")
    ascending = tables.page("Bus", sort_by="v_nom", sort_dir="asc")
    descending = tables.page("Bus", sort_by="v_nom", sort_dir="desc")
    unknown = tables.page("Bus", sort_by="not_a_column", sort_dir="desc")

    assert ascending["index"] == [f"b{i:02d}" for i in range(BUS_COUNT)]
    assert descending["index"] == list(reversed(ascending["index"]))
    assert unknown["index"] == unsorted["index"]


_DC_BUSES = [f"b{i:02d}" for i in range(BUS_COUNT) if i % 2]


@pytest.mark.parametrize(
    ("params", "index", "total"),
    [
        ({"search": "dc"}, _DC_BUSES, DC_BUS_COUNT),
        ({"search": "DC"}, _DC_BUSES, DC_BUS_COUNT),
        ({"search": "380"}, ["b00"], 1),
        # The total is the filtered count, not the page and not the whole table.
        ({"search": "dc", "limit": 2}, _DC_BUSES[:2], DC_BUS_COUNT),
        ({"name_eq": "b07"}, ["b07"], 1),
        ({"name_eq": "nothing"}, [], 0),
    ],
    ids=[
        "search-lower-case",
        "search-upper-case",
        "search-reads-numbers-as-text",
        "search-total-ignores-the-page",
        "name-eq-single-row",
        "name-eq-no-match",
    ],
)
def test_search_and_name_filter_narrow_the_page_and_its_total(
    tables: Tables, params: dict[str, Any], index: list[str], total: int
) -> None:
    body = tables.page("Bus", **params)

    assert body["index"] == index
    assert body["total"] == total
    assert len(body["data"]) == len(index)


def test_reading_a_page_never_builds_the_network(
    tables: Tables, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The table route reads the record through the SQL door, never a full
    `pypsa.Network` build.

    Patches `PyPSA.build` on the tool's class, since `load_network` is imported by
    name and a module patch misses it.
    """

    def _boom(self: object, record: object) -> pypsa.Network:
        msg = f"PyPSA.build should never be called, got {record}"
        raise AssertionError(msg)

    monkeypatch.setattr(type(PyPSA), "build", _boom)

    tables.page("Bus")


def _drop_the_schema_attributes(record: RecordedNetwork) -> None:
    manifest = record.record_dir / "manifest.json"
    body = json.loads(manifest.read_text())
    body["schema"]["meta"].pop("attributes")
    manifest.write_text(json.dumps(body))


@pytest.mark.parametrize(
    ("component", "damage", "status", "fragment"),
    [
        ("Nonesuch", None, 404, "Nonesuch"),
        # A manifest without `schema.meta.attributes` is a corrupt record.
        ("Bus", _drop_the_schema_attributes, 422, "attributes"),
    ],
    ids=["unknown-component", "corrupt-manifest"],
)
def test_a_table_that_cannot_be_read_answers_its_status(
    tables: Tables,
    component: str,
    damage: Callable[[RecordedNetwork], None] | None,
    status: int,
    fragment: str,
) -> None:
    if damage is not None:
        damage(tables.record)

    res = tables.get(component)

    assert res.status_code == status, res.text
    assert fragment in res.json()["detail"]


def test_an_input_column_carries_its_unit_description_and_default(
    tables: Tables,
) -> None:
    body = tables.page("Generator")
    attributes = body["attributes"]

    assert body["description"]
    assert attributes["p_nom"]["unit"] == "MW"
    assert attributes["p_nom"]["description"]
    assert attributes["p_nom"]["default"] == 0.0
    assert set(attributes) == set(body["columns"])


def _solved_network() -> pypsa.Network:
    """Solved, with an hourly cost on every second generator."""
    network = _network()
    network.add("Load", "l0", bus="b00", p_set=5.0)
    network.generators["marginal_cost"] = 1.0
    for name in ("g1", "g3"):
        network.generators_t.marginal_cost[name] = [1.0, 2.0, 3.0]
    return solved(network)


@pytest.fixture
def solved_tables(app: FastAPI) -> Tables:
    return Tables(TestClient(app), recorded_copy(_solved_network))


def _scenario_network() -> pypsa.Network:
    network = _network()
    network.set_scenarios({"low": 0.5, "high": 0.5})
    network.generators.loc[("high", "g0"), "p_nom"] = 15.0
    return network


def test_each_row_says_its_scenario(app: FastAPI) -> None:
    tables = Tables(TestClient(app), recorded_copy(_scenario_network))
    body = tables.page("Generator", name_eq="g0", sort_by="p_nom")

    assert body["scenarios"] == ["low", "high"]
    nominal = body["columns"].index("p_nom")
    assert [row[nominal] for row in body["data"]] == [10.0, 15.0]


def test_a_network_without_scenarios_names_none(tables: Tables) -> None:
    assert tables.page("Generator")["scenarios"] is None


@pytest.mark.parametrize(
    ("column", "group", "unit"),
    [
        ("bus", "input", None),
        ("marginal_cost", "input", "currency/MWh"),
        ("p_nom_opt", "result", "MW"),
    ],
)
def test_a_column_carries_its_group_unit_and_description(
    solved_tables: Tables, column: str, group: str, unit: str | None
) -> None:
    body = solved_tables.page("Generator")

    assert column in body["columns"]
    entry = body["attributes"][column]
    assert entry["group"] == group
    assert entry["unit"] == unit
    assert entry["description"]


def test_the_group_of_a_bus_column_says_whether_pypsa_knows_it(
    tables: Tables,
) -> None:
    body = tables.page("Bus")

    groups = {name: entry["group"] for name, entry in body["attributes"].items()}
    assert {groups[c] for c in ("carrier", "type", "x", "y")} == {"input"}
    assert groups["rank"] == "own"
    assert body["dtypes"]["rank"] == "int64"
    assert body["data"][3][body["columns"].index("rank")] == 3


def test_a_series_cell_is_empty_and_named_by_its_position_in_the_page(
    solved_tables: Tables,
) -> None:
    body = solved_tables.page("Generator", offset=1, limit=3)

    column = body["columns"].index("marginal_cost")
    assert body["index"] == ["g1", "g2", "g3"]
    assert [row[column] for row in body["data"]] == [None, 1.0, None]
    assert body["series"] == {"marginal_cost": [0, 2]}


def test_an_infinite_value_and_default_are_null(tables: Tables) -> None:
    body = tables.page("Generator")

    column = body["columns"].index("p_nom_max")
    assert body["data"][0][column] is None
    assert body["attributes"]["p_nom_max"]["default"] is None
    assert body["series"] == {}
