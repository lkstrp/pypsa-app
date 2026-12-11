"""A map layer's render: ready with its source hash, or missing with its path."""

from __future__ import annotations

import asyncio
import shutil
import uuid
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import BlobGoneError
from pypsa_app.backend.schemas.maps import MapLayer, MapSource
from pypsa_app.backend.services.maps.render import render_layer
from pypsa_app.backend.services.projects import publish as hub
from pypsa_app.backend.workdir.paths import project_dir
from tests.backend.services.charts.inputs import write_project_grid
from tests.support.hubstore import hub_bucket
from tests.support.networks import add_record_network, dispatch_network, solved
from tests.support.settings import settings_override
from tests.support.users import add_project, admin_user
from tests.support.workdir import materialize, put_file, tier_fetcher

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project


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


@pytest.fixture
def lazy_wind(
    db: Session, project: Project, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    """The grid file published to a bucket, its workdir copy a dangling tier link."""
    for _ in hub_bucket(monkeypatch):
        settings_override(mode="server", store_lazy_min_bytes=100)
        materialize(project)
        put_file(project, "data/wind.nc", b"w" * 500)
        hub.request_publish(db, project.id, cause="write")
        db.commit()
        assert hub.publish_project(project.id).version is not None
        shutil.rmtree(project_dir(project))
        hub.ensure_current(project.id)
        assert not (project_dir(project) / "data/wind.nc").exists()
        yield


@pytest.mark.usefixtures("lazy_wind")
def test_a_blob_gone_from_every_cluster_is_missing_with_its_path(
    db: Session, project: Project
) -> None:
    def gone(_digest: str, _size: int | None) -> Path:
        msg = "gone"
        raise BlobGoneError(msg)

    with tier_fetcher(gone):
        out = asyncio.run(render_layer(db, project, grid_layer())).root

    assert out.state == "missing"
    assert out.path == "data/wind.nc"
