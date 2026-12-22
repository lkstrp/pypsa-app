"""Map documents: CRUD, the concurrency token and layer validation."""

from typing import Any

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.maps import router as maps_router
from pypsa_app.backend.models import Project, ProjectRole
from pypsa_app.backend.workdir.paths import project_dir
from tests.backend.services.charts.inputs import write_project_grid
from tests.support.door import add_pypsa_eur_run
from tests.support.maps import map_layer_json
from tests.support.networks import add_record_network, dispatch_network, solved
from tests.support.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    authenticate_as,
)


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((maps_router, "/maps"),)


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


@pytest.fixture
def project(db: Session) -> Project:
    return add_project(db, admin_user(db))


def grid_layer(id_: str = "l1", **over: Any) -> dict[str, Any]:
    return {**map_layer_json(id_=id_), **over}


def spec_of(*layers: dict[str, Any]) -> dict[str, Any]:
    return {
        "version": 1,
        "camera": {"center": [10.0, 50.0], "zoom": 4.0},
        "basemap": None,
        "layers": list(layers),
    }


def create(client: TestClient, project: Project, **body: Any) -> dict[str, Any]:
    res = client.post("/maps/", json={"project_id": str(project.id), **body})
    assert res.status_code == 201, res.text
    return res.json()


def test_create_defaults_and_read_back(client: TestClient, project: Project) -> None:
    made = create(client, project)

    assert made["name"] == "Untitled map"
    assert made["spec"]["layers"] == []
    got = client.get(f"/maps/{made['id']}")
    assert got.status_code == 200
    assert got.json() == made


def test_list_is_per_project_newest_first(
    client: TestClient, db: Session, project: Project
) -> None:
    other = add_project(db, admin_user(db))
    first = create(client, project, name="a", spec=spec_of(grid_layer()))
    second = create(client, project, name="b")
    create(client, other, name="elsewhere")

    res = client.get("/maps/", params={"project_id": str(project.id)})

    assert res.status_code == 200
    items = res.json()
    assert [i["id"] for i in items] == [second["id"], first["id"]]
    assert [i["layer_count"] for i in items] == [0, 1]


def test_a_viewer_reads_but_every_write_is_403(
    app: FastAPI, client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)
    made = create(client, project)
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)

    assert client.get(f"/maps/{made['id']}").status_code == 200
    assert (
        client.get("/maps/", params={"project_id": str(project.id)}).status_code == 200
    )
    posted = client.post("/maps/", json={"project_id": str(project.id)})
    put = client.put(f"/maps/{made['id']}", json={"updated_at": made["updated_at"]})
    dup = client.post(f"/maps/{made['id']}/duplicate")
    gone = client.delete(f"/maps/{made['id']}")
    assert [r.status_code for r in (posted, put, dup, gone)] == [403] * 4


def test_a_stale_token_is_409_with_the_current_map(
    client: TestClient, project: Project
) -> None:
    made = create(client, project)
    saved = client.put(
        f"/maps/{made['id']}",
        json={"updated_at": made["updated_at"], "name": "new"},
    )
    assert saved.status_code == 200

    stale = client.put(
        f"/maps/{made['id']}",
        json={"updated_at": made["updated_at"], "name": "lost"},
    )

    assert stale.status_code == 409
    body = stale.json()
    assert body["code"] == "map_conflict"
    assert body["map"]["name"] == "new"
    assert client.get(f"/maps/{made['id']}").json()["name"] == "new"


def test_put_changes_only_the_fields_it_carries(
    client: TestClient, project: Project
) -> None:
    made = create(client, project, spec=spec_of(grid_layer()))

    renamed = client.put(
        f"/maps/{made['id']}",
        json={"updated_at": made["updated_at"], "name": "Wind"},
    )
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "Wind"
    assert renamed.json()["spec"] == made["spec"]

    emptied = client.put(
        f"/maps/{made['id']}",
        json={"updated_at": renamed.json()["updated_at"], "spec": spec_of()},
    )
    assert emptied.status_code == 200
    assert emptied.json()["name"] == "Wind"
    assert emptied.json()["spec"]["layers"] == []


def test_duplicate_copies_the_spec_under_a_new_id(
    client: TestClient, project: Project
) -> None:
    made = create(client, project, name="X", spec=spec_of(grid_layer()))

    res = client.post(f"/maps/{made['id']}/duplicate")

    assert res.status_code == 201
    copy = res.json()
    assert copy["name"] == "X copy"
    assert copy["id"] != made["id"]
    assert copy["spec"] == made["spec"]


def test_delete(client: TestClient, project: Project) -> None:
    made = create(client, project)

    assert client.delete(f"/maps/{made['id']}").status_code == 204
    assert client.get(f"/maps/{made['id']}").status_code == 404


@pytest.mark.parametrize(
    ("layer", "reason"),
    [
        (grid_layer(type="heatmap"), "unknown layer type 'heatmap'"),
        (
            grid_layer(params={"form": "cells", "query": {"nope": 1}}),
            "grid.query.nope: Extra inputs are not permitted",
        ),
        (
            grid_layer(source={"kind": "file", "path": "/etc/passwd", "hash": None}),
            "must be project-relative",
        ),
        (
            grid_layer(source={"kind": "network", "path": "n.nc", "hash": None}),
            "a grid layer reads a file, not a network",
        ),
    ],
    ids=["unknown-type", "bad-params", "absolute-path", "wrong-source-kind"],
)
def test_a_bad_layer_is_422_on_create_and_save(
    client: TestClient, project: Project, layer: dict[str, Any], reason: str
) -> None:
    res = client.post(
        "/maps/", json={"project_id": str(project.id), "spec": spec_of(layer)}
    )
    assert res.status_code == 422
    assert reason in res.json()["detail"]

    made = create(client, project)
    res = client.put(
        f"/maps/{made['id']}",
        json={"updated_at": made["updated_at"], "spec": spec_of(layer)},
    )
    assert res.status_code == 422
    assert reason in res.json()["detail"]


# --- layer render and picker sources ------------------------------------------


def _render(client: TestClient, project: Project, layer: dict[str, Any]) -> Any:
    return client.post(
        "/maps/layers/render", json={"project_id": str(project.id), "layer": layer}
    )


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

    res = client.get("/maps/sources", params={"project_id": str(project.id)})

    assert res.status_code == 200, res.text
    body = res.json()
    assert [n["path"] for n in body["networks"]] == ["networks/a.record"]
    assert body["run_files"] == []
    assert body["project_files"] == [
        {"path": "data/regions.json", "name": "regions.json"},
        {"path": "data/wind.nc", "name": "wind.nc"},
        {"path": "runs/out/solar.nc", "name": "solar.nc"},
    ]
