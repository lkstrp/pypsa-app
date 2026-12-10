"""A map layer's render: ready with its source hash, or missing with its path."""

import asyncio
import uuid

import pytest
from sqlalchemy.orm import Session

from pypsa_app.backend.models import Project
from pypsa_app.backend.schemas.maps import MapLayer, MapSource
from pypsa_app.backend.services.maps.render import render_layer
from tests.backend.services.charts.inputs import write_project_grid
from tests.support.networks import add_record_network, dispatch_network, solved
from tests.support.users import add_project, admin_user


@pytest.fixture
def project(db: Session) -> Project:
    return add_project(db, admin_user(db))


def grid_layer(path: str = "data/wind.nc") -> MapLayer:
    return MapLayer(
        id="l1",
        type="grid",
        name=None,
        source=MapSource(kind="file", path=path, hash=None),
        params={"form": "cells", "query": {"variable": "wind"}},
        visible=True,
        opacity=None,
    )


def test_a_ready_layer_returns_the_chart_and_its_hash(
    db: Session, project: Project
) -> None:
    write_project_grid(project)

    out = asyncio.run(render_layer(db, project, grid_layer())).root

    assert out.state == "ready"
    assert out.chart.data.kind == "grid"
    assert len(out.hash) == 64


def test_the_hash_changes_when_the_source_is_rewritten(
    db: Session, project: Project
) -> None:
    write_project_grid(project)
    first = asyncio.run(render_layer(db, project, grid_layer())).root
    again = asyncio.run(render_layer(db, project, grid_layer())).root
    write_project_grid(project, times=3)
    changed = asyncio.run(render_layer(db, project, grid_layer())).root

    assert again.hash == first.hash
    assert changed.hash != first.hash


def test_a_missing_file_is_missing_with_its_path(db: Session, project: Project) -> None:
    out = asyncio.run(render_layer(db, project, grid_layer("data/gone.nc"))).root

    assert out.model_dump() == {"state": "missing", "path": "data/gone.nc"}


def test_a_missing_network_is_missing(db: Session, project: Project) -> None:
    layer = MapLayer(
        id="n1",
        type="capacity_map",
        source=MapSource(kind="network", path="networks/none.record"),
        params={},
    )

    out = asyncio.run(render_layer(db, project, layer)).root

    assert out.model_dump() == {"state": "missing", "path": "networks/none.record"}


def test_a_ready_network_layer_renders(db: Session, project: Project) -> None:
    path = f"networks/{uuid.uuid4().hex[:8]}.record"
    add_record_network(project, path, solved(dispatch_network()))
    layer = MapLayer(
        id="n1",
        type="capacity_map",
        source=MapSource(kind="network", path=path),
        params={},
    )

    out = asyncio.run(render_layer(db, project, layer)).root

    assert out.state == "ready"
