"""Rendering a map layer: its chart, the hash of what it read, or the source
that is gone, and the sources a layer can be pointed at.
"""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from pypsa_app.backend.errors import BlobGoneError, NotFoundError
from pypsa_app.backend.schemas.maps import (
    MapLayerMissing,
    MapLayerReady,
    MapLayerRender,
    MapSourceFile,
    MapSourceNetwork,
    MapSources,
)
from pypsa_app.backend.services.charts.inputs.kinds import NETCDF, RASTER
from pypsa_app.backend.services.charts.render import render_chart_bound
from pypsa_app.backend.services.maps.layers import definition_of
from pypsa_app.backend.services.networks.scan import ready_networks
from pypsa_app.backend.services.projects.files import MissingFileError
from pypsa_app.backend.workdir.record import RECORD_SUFFIX
from pypsa_app.backend.workdir.tree import walk_visible

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.maps import MapLayer

# What the grid and geometry sources read.
PICKABLE_SUFFIXES = NETCDF | RASTER | {".geojson"}


async def render_layer(
    db: Session, project: Project, layer: MapLayer
) -> MapLayerRender:
    """The layer drawn with the hash of every path it reads.

    A source that is gone, or whose blob left every cluster, answers `missing`.
    A live run's file raises as `/charts/render` does.
    """
    definition = definition_of(layer)
    try:
        chart, bound = await render_chart_bound(db, project, definition)
    except BlobGoneError:
        return MapLayerRender(MapLayerMissing(path=layer.source.path))
    except NotFoundError as exc:
        if isinstance(exc, MissingFileError):
            return MapLayerRender(MapLayerMissing(path=exc.file_state.path))
        if layer.source.kind == "network":
            return MapLayerRender(MapLayerMissing(path=layer.source.path))
        raise
    return MapLayerRender(MapLayerReady(hash=bound.version, chart=chart))


def map_sources(db: Session, project: Project) -> MapSources:
    """The ready networks and the workdir files a layer can read. Every run file
    lives in the workdir once delivered, so no file is held apart as a run's.
    """
    networks = [
        MapSourceNetwork(path=entry.path, name=entry.name)
        for entry in ready_networks(db, project)
    ]
    paths = {rel for rel, _target in walk_visible(project, "", fetch=False)}
    project_files: list[MapSourceFile] = []
    for path in sorted(paths):
        parts = PurePosixPath(path).parts
        if PurePosixPath(path).suffix.lower() not in PICKABLE_SUFFIXES or any(
            part.endswith(RECORD_SUFFIX) for part in parts
        ):
            continue
        project_files.append(MapSourceFile(path=path, name=path.rsplit("/", 1)[-1]))
    return MapSources(networks=networks, run_files=[], project_files=project_files)
