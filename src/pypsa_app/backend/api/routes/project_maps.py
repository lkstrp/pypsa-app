"""A project's map sources and layer rendering."""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import Authorized, get_db, require_project
from pypsa_app.backend.api.ratelimit import rate_limit_expensive
from pypsa_app.backend.models import Project
from pypsa_app.backend.schemas.maps import (
    MapLayerRender,
    MapLayerRenderRequest,
    MapSources,
)
from pypsa_app.backend.services.maps.render import map_sources, render_layer

router = APIRouter()


@router.get("/{project_id}/map-sources")
def list_sources(
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
) -> MapSources:
    """Return the ready networks and the grid or geometry files a layer can read."""
    return map_sources(db, auth.model)


@router.post(
    "/{project_id}/map-layers/render", dependencies=[Depends(rate_limit_expensive)]
)
async def render_map_layer(
    body: MapLayerRenderRequest,
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
) -> MapLayerRender:
    """Draw one layer with the hash of its source.

    `missing` with the path for a source that is gone. A file a live run may
    still write answers 409, as `/charts/render` does.
    """
    return await render_layer(db, auth.model, body.layer)
