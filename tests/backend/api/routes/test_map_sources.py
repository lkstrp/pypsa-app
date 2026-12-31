"""The map source routes: GET .../map/sources and GET .../map/values."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from limits.aio.storage import MemoryStorage

from pypsa_app.backend import settings as settings_module
from pypsa_app.backend.api.ratelimit import build_rate_limiter
from pypsa_app.backend.api.routes.project_maps import router as maps_router
from pypsa_app.backend.api.routes.project_networks import router as networks_router
from pypsa_app.backend.models import Project, ProjectRole
from pypsa_app.backend.services.map.catalog import (
    network_map_sources,
)
from pypsa_app.backend.services.map.values import (
    network_source_values,
)
from pypsa_app.backend.workdir.paths import project_dir
from tests.backend.services.charts.inputs import write_project_grid
from tests.backend.services.map.helpers import solved_dispatch
from tests.support.door import add_pypsa_eur_run
from tests.support.maps import map_layer_json
from tests.support.networks import (
    add_project_record,
    add_record_network,
    dispatch_network,
    solved,
)
from tests.support.ratelimit import limit_expensive_to_one
from tests.support.record_copies import recorded_copy
from tests.support.settings import settings_override
from tests.support.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    authenticate_as,
)

if TYPE_CHECKING:
    import httpx
    from fastapi import APIRouter, FastAPI
    from sqlalchemy.orm import Session

    from tests.support.networks import RecordedNetwork


# --- HTTP wiring: GET .../map/sources and GET .../map/values --------------
#
# Thin-adapter checks only: the route mounts, parses its query params, applies
# the shared `record_missing` 404 guard, and serializes exactly what the
# service already returns. The service's own behavior (catalog contents,
# value semantics) is covered in `tests/backend/services/map`, not re-verified
# here.


# One worker writes the record.
pytestmark = pytest.mark.xdist_group("map_dispatch")


# --- HTTP wiring: GET .../map/sources and GET .../map/values --------------
#
# Thin-adapter checks only: the route mounts, parses its query params, applies
# the shared `record_missing` 404 guard, and serializes exactly what the
# service already returns. The service's own behavior (catalog contents,
# value semantics) is covered in `tests/backend/services/map`, not re-verified
# here.


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((networks_router, "/projects"), (maps_router, "/projects"))


@dataclass(frozen=True)
class SourcesClient:
    client: TestClient
    record: RecordedNetwork

    def sources(self, **params: Any) -> httpx.Response:
        return self.record.get(self.client, "map/sources", **params)

    def values(self, **params: Any) -> httpx.Response:
        return self.record.get(self.client, "map/values", **params)


@pytest.fixture
def http_client(app: FastAPI) -> SourcesClient:
    """One solved dispatch record, registered for HTTP calls.

    The services read the same record directly, so a test can compare the body
    with the service's own return value.
    """
    return SourcesClient(TestClient(app), recorded_copy(solved_dispatch))


def test_the_sources_endpoint_returns_the_service_catalog(
    http_client: SourcesClient,
) -> None:
    expected = network_map_sources(http_client.record.record_dir, None)

    res = http_client.sources()

    assert res.status_code == 200, res.text
    assert res.json() == expected.model_dump(mode="json")


def test_the_values_endpoint_returns_the_service_payload(
    http_client: SourcesClient,
) -> None:
    expected = network_source_values(
        http_client.record.record_dir,
        None,
        "bus",
        "a:Bus.marginal_price",
        step=None,
        start=None,
        end=None,
    )

    res = http_client.values(target="bus", source="a:Bus.marginal_price")

    assert res.status_code == 200, res.text
    assert res.json() == expected.model_dump(mode="json")


def test_the_values_endpoint_passes_through_step_and_window(
    http_client: SourcesClient,
) -> None:
    start = pd.Timestamp("2024-01-01T00:00:00")
    end = pd.Timestamp("2024-01-01T01:00:00")
    expected = network_source_values(
        http_client.record.record_dir,
        None,
        "branch",
        "a:Link.p0",
        step="snapshot",
        start=start,
        end=end,
    )

    res = http_client.values(
        target="branch",
        source="a:Link.p0",
        step="snapshot",
        start=start.isoformat(),
        end=end.isoformat(),
    )

    assert res.status_code == 200, res.text
    assert res.json() == expected.model_dump(mode="json")
    # The window actually took effect (one snapshot of two), not merely
    # accepted and ignored.
    assert expected.steps is not None
    assert expected.steps.start == [start.isoformat()]


@pytest.mark.parametrize(
    ("endpoint", "params", "status", "fragment"),
    [
        ("sources", {"carrier": "nonesuch"}, 404, "nonesuch"),
        (
            "values",
            {"target": "branch", "source": "a:Generator.p_nom"},
            404,
            "Generator",
        ),
        ("values", {"target": "bus", "source": "s:nonesuch"}, 404, "nonesuch"),
        ("values", {"target": "bus", "source": "x:foo"}, 422, "source must be"),
        ("values", {"target": "bus", "source": "a:Bus.carrier"}, 422, "categorical"),
    ],
    ids=[
        "unknown-carrier",
        "unknown-component",
        "unknown-source",
        "malformed-source",
        "categorical-source",
    ],
)
def test_a_bad_map_query_answers_its_status_through_http(
    http_client: SourcesClient,
    endpoint: str,
    params: dict[str, str],
    status: int,
    fragment: str,
) -> None:
    res = getattr(http_client, endpoint)(**params)

    assert res.status_code == status, res.text
    assert fragment in res.text


def test_the_values_endpoint_accepts_a_catalog_ref(http_client: SourcesClient) -> None:
    sources = http_client.sources().json()
    statistic = sources["statistics"]["bus"][0]
    attribute = next(
        e for e in sources["attributes"]["Bus"] if e["name"] == "marginal_price"
    )
    v_nom = next(e for e in sources["attributes"]["Bus"] if e["name"] == "v_nom")

    # A statistic entry has a label and no description, an attribute entry the reverse.
    assert "Optimal Capacity" in {e["label"] for e in sources["statistics"]["bus"]}
    assert all(e["description"] is None for e in sources["statistics"]["bus"])
    assert v_nom["description"]
    assert v_nom["label"] is None
    for entry in (statistic, attribute):
        res = http_client.values(target="bus", source=entry["ref"])
        assert res.status_code == 200, res.text


def test_a_rate_limited_map_values_read_is_429(
    app: FastAPI, http_client: SourcesClient
) -> None:
    settings_override(mode="server", infra={"ratelimit_expensive": "1/minute"})
    app.state.rate_limiter = build_rate_limiter(
        settings_module.settings.infra, storage=MemoryStorage()
    )

    codes = [
        http_client.values(target="bus", source="a:Bus.marginal_price").status_code
        for _ in range(2)
    ]

    assert codes[-1] == 429, codes


def test_the_project_map_sources_and_render_routes_answer(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    authenticate_as(app, user)
    client = TestClient(app)

    sources = client.get(f"/projects/{project.id}/map-sources")
    layer = {**map_layer_json(), "source": {"kind": "file", "path": "gone.nc"}}
    render = client.post(
        f"/projects/{project.id}/map-layers/render", json={"layer": layer}
    )

    assert sources.status_code == 200, sources.text
    assert sources.json()["networks"] == []
    assert render.status_code == 200, render.text
    assert render.json() == {"state": "missing", "path": "gone.nc"}


# --- layer render and picker sources, through the project routes ----------


def grid_layer(id_: str = "l1", **over: Any) -> dict[str, Any]:
    return {**map_layer_json(id_=id_), **over}


def _render(client: TestClient, project: Project, layer: dict[str, Any]) -> Any:
    return client.post(
        f"/projects/{project.id}/map-layers/render", json={"layer": layer}
    )


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


@pytest.fixture
def project(db: Session) -> Project:
    return add_project(db, admin_user(db))


def wind_layer(path: str = "data/wind.nc") -> dict[str, Any]:
    return grid_layer(
        source={"kind": "file", "path": path, "hash": None},
        params={"form": "cells", "query": {"variable": "wind"}},
    )


@pytest.mark.parametrize("caller_role", ["owner", "viewer"])
def test_render_a_ready_layer_returns_its_hash(
    app: FastAPI,
    client: TestClient,
    db: Session,
    project: Project,
    caller_role: str,
) -> None:
    write_project_grid(project)
    if caller_role == "viewer":
        viewer = add_user(db)
        add_member(db, project, viewer, ProjectRole.VIEWER)
        authenticate_as(app, viewer)

    res = _render(client, project, wind_layer())

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["state"] == "ready"
    assert len(body["hash"]) == 64
    assert body["chart"]["data"]["kind"] == "grid"


@pytest.mark.parametrize(
    ("layer", "path"),
    [
        (wind_layer("data/gone.nc"), "data/gone.nc"),
        (
            grid_layer(
                type="capacity_map",
                source={"kind": "network", "path": "networks/x.record", "hash": None},
                params={},
            ),
            "networks/x.record",
        ),
    ],
    ids=["file", "network"],
)
def test_render_a_missing_source_returns_missing_with_its_path(
    client: TestClient, project: Project, layer: dict[str, Any], path: str
) -> None:
    res = _render(client, project, layer)

    assert res.status_code == 200, res.text
    assert res.json() == {"state": "missing", "path": path}


def test_render_a_file_a_live_run_may_write_answers_409(app: FastAPI, door) -> None:
    db, project, _fake = door
    add_pypsa_eur_run(db, project)

    res = _render(TestClient(app), project, wind_layer())

    assert res.status_code == 409, res.text
    assert res.json()["state"] == "live"


def test_render_an_invalid_layer_is_422(client: TestClient, project: Project) -> None:
    res = _render(client, project, grid_layer(type="nope"))

    assert res.status_code == 422
    assert "unknown layer type 'nope'" in res.text


def test_sources_list_networks_and_workdir_files(
    client: TestClient, project: Project
) -> None:
    write_project_grid(project, "data/wind.nc")
    write_project_grid(project, "runs/out/solar.nc")
    (project_dir(project) / "data" / "regions.json").write_text("{}")
    (project_dir(project) / "data" / "notes.csv").write_text("a,b\n")
    add_record_network(project, "networks/a.record", solved(dispatch_network()))

    res = client.get(f"/projects/{project.id}/map-sources")

    assert res.status_code == 200, res.text
    body = res.json()
    assert [n["path"] for n in body["networks"]] == ["networks/a.record"]
    assert body["run_files"] == []
    assert body["project_files"] == [
        {"path": "data/regions.json", "name": "regions.json"},
        {"path": "data/wind.nc", "name": "wind.nc"},
        {"path": "runs/out/solar.nc", "name": "solar.nc"},
    ]


@pytest.mark.parametrize("route", ["map", "map/sources"])
def test_a_second_map_read_past_the_expensive_limit_is_429(
    app: FastAPI, db: Session, route: str
) -> None:
    record = add_project_record(db, admin_user(db), solved(dispatch_network()))
    client = TestClient(app)
    limit_expensive_to_one(app)

    codes = [record.get(client, route).status_code for _ in range(2)]

    assert codes == [200, 429]
