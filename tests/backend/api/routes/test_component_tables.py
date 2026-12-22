"""The component table endpoint: one page of a component's static attributes.

Asserted through HTTP, because the page is a read of the stored record and the
route is the only thing that knows how to ask for one. The network is written
as a record directly rather than uploaded, so a slow import flow does not sit
between the assertion and what it is about.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import pandas as pd
import pypsa
import pytest
from datarecord.tools.pypsa import PyPSA
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.project_networks import router as networks_router
from tests.support.networks import RecordedNetwork, solved, write_record_network

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    import httpx
    from fastapi import APIRouter, FastAPI

BUS_COUNT = 12
DC_BUS_COUNT = 6
GENERATOR_COUNT = 4


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((networks_router, "/projects"),)


@pytest.fixture
def network() -> pypsa.Network:
    """Two component types, one with more rows than a page holds.

    Distinct `v_nom` values, so sorting and paging have something unambiguous
    to say.
    """
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=3, freq="h"))
    n.add("Carrier", ["AC", "DC", "wind"])
    for i in range(BUS_COUNT):
        n.add("Bus", f"b{i:02d}", carrier="AC" if i % 2 == 0 else "DC", v_nom=380 + i)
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
def tables(app: FastAPI, network: pypsa.Network, tmp_path: Path) -> Tables:
    """One network, stored as a record, reachable through the routes."""
    return Tables(TestClient(app), write_record_network(network, tmp_path))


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


def _remove_the_record(record: RecordedNetwork) -> None:
    shutil.rmtree(record.record_dir)


def _drop_the_schema_attributes(record: RecordedNetwork) -> None:
    manifest = record.record_dir / "manifest.json"
    body = json.loads(manifest.read_text())
    body["schema"]["meta"].pop("attributes")
    manifest.write_text(json.dumps(body))


@pytest.mark.parametrize(
    ("component", "damage", "status", "fragment"),
    [
        # A missing record reads as gone, not as an unknown component.
        ("Bus", _remove_the_record, 404, "Network not found"),
        ("Nonesuch", None, 404, "Nonesuch"),
        # A manifest without `schema.meta.attributes` is a corrupt record.
        ("Bus", _drop_the_schema_attributes, 422, "attributes"),
    ],
    ids=["missing-record", "unknown-component", "corrupt-manifest"],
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
    assert set(attributes) <= set(body["columns"])


def test_a_solved_tables_output_columns_carry_no_description(
    app: FastAPI, network: pypsa.Network, tmp_path: Path
) -> None:
    network.add("Load", "l0", bus="b00", p_set=5.0)
    network.generators["marginal_cost"] = 1.0
    solved_tables = Tables(
        TestClient(app), write_record_network(solved(network), tmp_path)
    )
    body = solved_tables.page("Generator")

    outputs = [
        entry for name, entry in body["attributes"].items() if name.endswith("_opt")
    ]
    assert all(entry["description"] is None for entry in outputs)
    assert all(entry["unit"] for entry in outputs)
