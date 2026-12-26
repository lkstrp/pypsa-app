"""`POST /charts/render`: the stateless chart surface."""

from __future__ import annotations

import json
import shutil
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import h5py
import pytest
import rasterio
from fastapi.testclient import TestClient
from limits.aio.storage import MemoryStorage

from pypsa_app.backend import settings as settings_module
from pypsa_app.backend.api.ratelimit import build_rate_limiter
from pypsa_app.backend.api.routes.charts import router as charts_router
from pypsa_app.backend.models import ProjectRole
from pypsa_app.backend.services.charts.sources import sankey as sankey_source
from pypsa_app.backend.workdir.paths import project_dir
from tests.backend.services.charts.inputs import write_grid
from tests.support.door import add_pypsa_eur_run
from tests.support.linked_files import MARKER, add_reference, write_marker
from tests.support.networks import add_record_network, dispatch_network, solved
from tests.support.settings import settings_override
from tests.support.users import (
    add_member,
    add_project,
    add_user,
    authenticate_as,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from fastapi import APIRouter, FastAPI
    from sqlalchemy.orm import Session

GALLERY_INPUTS = Path(__file__).parents[2] / "services" / "charts" / "gallery_inputs"

_QUERY = {"metric": "optimal_capacity", "groupby": ["carrier"]}


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((charts_router, ""),)


@pytest.fixture(scope="module")
def solved_network() -> object:
    return solved(dispatch_network())


def _row(project, network) -> str:
    return add_record_network(
        project, f"networks/{uuid.uuid4().hex[:8]}.record", network
    )


def _body(project, networks: list[str], **extra: object) -> dict:
    return {
        "project_id": str(project.id),
        "definition": {
            "source": "statistics",
            "form": "stacked_bar",
            "query": _QUERY,
            "networks": networks,
            **extra,
        },
    }


def test_the_sources_listing_is_gone(app: FastAPI, db: Session) -> None:
    authenticate_as(app, add_user(db))

    assert TestClient(app).get("/charts/sources").status_code == 404


def test_a_viewer_gets_data_lint_directive_and_names(
    app: FastAPI, db: Session, solved_network
) -> None:
    project = add_project(db, add_user(db))
    path = _row(project, solved_network)
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)

    res = TestClient(app).post("/charts/render", json=_body(project, [path]))

    assert res.status_code == 200, res.text
    body = res.json()
    definition = body["definition"]
    assert (definition["source"], definition["form"]) == ("statistics", "stacked_bar")
    assert definition["networks"] == [path]
    assert definition["facet"] is None
    # the canonical definition carries the query's defaults
    assert definition["query"]["metric"] == "optimal_capacity"
    assert definition["query"]["groupby"] == ["carrier"]
    assert definition["query"]["drop_zero"] is True
    assert body["lint"]["panels"] == 1
    assert body["data"]["kind"] == "table"
    assert body["data"]["columns"] == ["carrier", "value"]
    assert body["data"]["encoding"]["x"] == "carrier"
    assert body["lint"]["points"] == len(body["data"]["rows"]) > 0
    assert body["unit"]
    assert "spec" not in body
    assert body["title"] == "Optimal capacity"
    assert [n["id"] for n in body["networks"]] == [path]
    assert body["networks"][0]["name"]


def test_a_non_member_gets_404(app: FastAPI, db: Session, solved_network) -> None:
    project = add_project(db, add_user(db))
    path = _row(project, solved_network)
    authenticate_as(app, add_user(db))

    res = TestClient(app).post("/charts/render", json=_body(project, [path]))

    assert res.status_code == 404, res.text


def test_a_missing_network_is_404_naming_it(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)

    res = TestClient(app).post(
        "/charts/render", json=_body(project, ["networks/gone.record"])
    )

    assert res.status_code == 404, res.text
    assert "networks/gone.record" in res.json()["detail"]


@pytest.mark.parametrize(
    ("extra", "loc", "fragments"),
    [
        (
            {"form": "pie"},
            ["body", "definition", "statistics", "form"],
            ("bar", "stacked_bar", "heatmap"),
        ),
        (
            {"source": "nope"},
            ["body", "definition"],
            ("statistics", "attribute", "sankey", "conversion_graph"),
        ),
        (
            {"query": {"metric": "x"}},
            ["body", "definition", "statistics", "query", "metric"],
            ("system_cost", "optimal_capacity"),
        ),
        (
            {"form": "heatmap", "facet": "network"},
            None,
            ("draws no facets",),
        ),
    ],
    ids=["bad-form", "unknown-source", "invalid-query", "facet-on-non-faceting-form"],
)
def test_an_invalid_definition_is_422_naming_the_field(
    app: FastAPI,
    db: Session,
    extra: dict,
    loc: list[str] | None,
    fragments: tuple[str, ...],
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)

    res = TestClient(app).post(
        "/charts/render", json=_body(project, ["a.record"], **extra)
    )

    assert res.status_code == 422, res.text
    [error] = res.json()["detail"]
    if loc is not None:
        assert error["loc"] == loc
    for fragment in fragments:
        assert fragment in error["msg"]


def test_a_rate_limited_render_is_429(app: FastAPI, db: Session) -> None:
    settings_override(mode="server", infra={"ratelimit_expensive": "2/minute"})
    app.state.rate_limiter = build_rate_limiter(
        settings_module.settings.infra, storage=MemoryStorage()
    )
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)
    client = TestClient(app)

    codes = [
        client.post(
            "/charts/render", json=_body(project, ["networks/x.record"])
        ).status_code
        for _ in range(3)
    ]

    assert codes == [404, 404, 429], codes


def test_a_facet_returns_two_panels_and_the_lint(
    app: FastAPI, db: Session, solved_network
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    first, second = _row(project, solved_network), _row(project, solved_network)
    authenticate_as(app, owner)

    res = TestClient(app).post(
        "/charts/render", json=_body(project, [first, second], facet="network")
    )

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["definition"]["facet"] == "network"
    assert body["data"]["encoding"]["facet"] == "network"
    assert body["data"]["columns"] == ["network", "carrier", "value"]
    assert body["lint"]["facet"] == "network"
    assert body["lint"]["panels"] == 2
    assert body["title"] == "Optimal capacity by network"


def test_a_facet_on_a_special_is_an_unknown_field(
    app: FastAPI, db: Session, solved_network
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    path = _row(project, solved_network)
    authenticate_as(app, owner)

    res = TestClient(app).post(
        "/charts/render",
        json={
            "project_id": str(project.id),
            "definition": {"source": "sankey", "networks": [path], "facet": "network"},
        },
    )

    assert res.status_code == 422, res.text
    assert "facet" in res.text
    assert "Extra inputs are not permitted" in res.text


# --- file-bound charts through the files door ---------------------------------

_GRID = {"source": "grid", "query": {}, "files": ["cutouts/wind.nc"]}


def _file_body(project) -> dict:
    return {"project_id": str(project.id), "definition": _GRID}


@pytest.mark.parametrize(("state", "status"), [("live", 409), ("missing", 404)])
def test_a_file_the_hub_cannot_serve_answers_with_the_doors_status_and_state(
    app: FastAPI, door, state: str, status: int
) -> None:
    db, project, _fake = door
    if state == "live":
        add_pypsa_eur_run(db, project)

    res = TestClient(app).post("/charts/render", json=_file_body(project))

    assert res.status_code == status, res.text
    body = res.json()
    assert body["state"] == state
    if state == "live":
        assert body["run_id"]


def test_a_present_file_renders_with_credit_and_no_networks(
    app: FastAPI, db: Session
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)
    target = project_dir(project) / "cutouts" / "wind.nc"
    target.parent.mkdir(parents=True)
    write_grid(target, variable="wind")
    definition = {**_GRID, "query": {"variable": "wind", "credit": "ERA5"}}

    res = TestClient(app).post(
        "/charts/render",
        json={"project_id": str(project.id), "definition": definition},
    )

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["networks"] == []
    assert body["credit"] == "ERA5"
    assert body["data"]["kind"] == "grid"


def _linked_netcdf(path: Path, marker: Path) -> None:
    write_grid(path, variable="wind")
    with h5py.File(path, "r+") as f:
        add_reference(f, "storage", marker)


def _linked_geotiff(path: Path, marker: Path) -> None:
    shutil.copy(GALLERY_INPUTS / "cells.tif", path)
    with rasterio.open(path, "r+") as dst:
        dst.update_tags(ns="OVERVIEWS", OVERVIEW_FILE=str(marker))


def _linked_geojson(path: Path, marker: Path) -> None:
    body = json.loads((GALLERY_INPUTS / "regions.geojson").read_text())
    body["crs"] = {"type": "link", "properties": {"href": marker.as_uri()}}
    path.write_text(json.dumps(body))


@pytest.mark.parametrize(
    ("file", "source", "craft", "reason"),
    [
        ("cells.nc", "grid", _linked_netcdf, "external storage"),
        ("cells.tif", "grid", _linked_geotiff, "an overview file"),
        ("regions.geojson", "geometry", _linked_geojson, "links its coordinate"),
    ],
    ids=["netcdf", "geotiff", "geojson"],
)
def test_a_file_that_points_at_another_is_a_422_with_the_reason(
    app: FastAPI,
    db: Session,
    tmp_path: Path,
    file: str,
    source: str,
    craft: Callable[[Path, Path], None],
    reason: str,
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)
    target = project_dir(project) / "inputs" / file
    target.parent.mkdir(parents=True)
    craft(target, write_marker(tmp_path / "outside"))
    definition = {"source": source, "query": {}, "files": [f"inputs/{file}"]}

    res = TestClient(app).post(
        "/charts/render",
        json={"project_id": str(project.id), "definition": definition},
    )

    assert res.status_code == 422, res.text
    assert f"inputs/{file}" in res.json()["detail"]
    assert reason in res.json()["detail"]
    assert "marker" not in res.text
    assert MARKER.decode() not in res.text


def test_an_oversized_sankey_is_a_422(
    app: FastAPI, db: Session, solved_network, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sankey_source, "MAX_SANKEY_EDGES", 1)
    project = add_project(db, add_user(db))
    path = _row(project, solved_network)
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)
    body = {
        "project_id": str(project.id),
        "definition": {"source": "sankey", "networks": [path]},
    }
    res = TestClient(app).post("/charts/render", json=body)
    assert res.status_code == 422, res.text
    assert "limit" in res.text
