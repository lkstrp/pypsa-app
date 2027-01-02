"""The size limits of a component page, asserted through its HTTP route."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pandas as pd
import pypsa
import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.project_networks import router as networks_router
from pypsa_app.backend.services.networks import tables
from tests.support.record_copies import recorded_copy

if TYPE_CHECKING:
    from collections.abc import Callable

    import httpx
    from fastapi import APIRouter, FastAPI

# One worker writes the record.
pytestmark = pytest.mark.xdist_group("component_page")


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((networks_router, "/projects"),)


def _network() -> pypsa.Network:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Bus", "b0", v_nom=380.0, location="abcde")
    n.add("Bus", "long-name", location="xxxxx-tail-1")
    for i in range(2, 6):
        n.add("Bus", f"b{i}", location=f"xxxxx-tail-{i}")
    n.add("Generator", "g0", bus="b0", p_nom=10.0, p_nom_extendable=True)
    return n


@pytest.fixture
def get(app: FastAPI) -> Callable[..., httpx.Response]:
    client = TestClient(app)
    record = recorded_copy(_network)

    def _get(component: str = "Bus", **params: Any) -> httpx.Response:
        return record.get(client, f"components/{component}", **params)

    return _get


def test_a_table_over_the_column_limit_is_refused(
    get: Callable[..., httpx.Response], monkeypatch: pytest.MonkeyPatch
) -> None:
    columns = len(get().json()["columns"])

    monkeypatch.setattr(tables, "MAX_COLUMNS", columns)
    assert get().status_code == 200

    monkeypatch.setattr(tables, "MAX_COLUMNS", columns - 1)
    refused = get()
    assert refused.status_code == 422, refused.text
    detail = refused.json()["detail"]
    assert "Bus" in detail
    assert str(columns - 1) in detail


def test_a_long_cell_is_cut_and_one_at_the_limit_is_not(
    get: Callable[..., httpx.Response], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tables, "MAX_CELL_CHARS", 5)

    body = get().json()

    assert body["index"][:2] == ["b0", "long-…"]
    location = body["columns"].index("location")
    assert [row[location] for row in body["data"][:2]] == ["abcde", "xxxxx…"]


def test_search_and_name_filter_see_the_text_beyond_the_cut(
    get: Callable[..., httpx.Response], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tables, "MAX_CELL_CHARS", 5)

    assert get(search="tail-3").json()["index"] == ["b3"]
    assert get(name_eq="long-name").json()["index"] == ["long-…"]


def test_a_sorted_page_with_an_offset_orders_on_the_whole_value(
    get: Callable[..., httpx.Response], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tables, "MAX_CELL_CHARS", 5)

    body = get(sort_by="location", sort_dir="desc", offset=1, limit=3).json()

    # Tail 5 sorts first, so the page holds tails 4, 3 and 2.
    assert body["index"] == ["b4", "b3", "b2"]


def test_numbers_booleans_and_nulls_are_not_rewritten(
    get: Callable[..., httpx.Response], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tables, "MAX_CELL_CHARS", 1)

    body = get("Generator").json()

    row = dict(zip(body["columns"], body["data"][0], strict=True))
    assert row["p_nom"] == 10.0
    assert row["p_nom_extendable"] is True
    # Stored as inf, which JSON cannot hold.
    assert row["p_nom_max"] is None
    # Stored as null.
    assert row["p_nom_set"] is None
