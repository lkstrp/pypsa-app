"""A map layer's render: ready with its source hash, or missing with its path."""

import asyncio
import uuid

import pytest
from sqlalchemy.orm import Session

from pypsa_app.backend.models import Project
from pypsa_app.backend.schemas.maps import MapLayer
from pypsa_app.backend.services.maps.render import render_layer
from tests.backend.services.charts.inputs import write_project_grid
from tests.support.maps import map_layer
from tests.support.record_copies import add_record_copy, solved_dispatch_network
from tests.support.users import add_project, admin_user


@pytest.fixture
def project(db: Session) -> Project:
    return add_project(db, admin_user(db))


def grid_layer(path: str = "data/wind.nc") -> MapLayer:
    return map_layer(path=path, params={"form": "cells", "query": {"variable": "wind"}})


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


@pytest.mark.xdist_group("map_records")
def test_a_ready_network_layer_renders(db: Session, project: Project) -> None:
    path = f"networks/{uuid.uuid4().hex[:8]}.record"
    add_record_copy(project, path, solved_dispatch_network)
    layer = map_layer("capacity_map", kind="network", path=path, params={}, id_="n1")

    out = asyncio.run(render_layer(db, project, layer)).root

    assert out.state == "ready"
