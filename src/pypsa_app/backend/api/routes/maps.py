"""Map document CRUD.

A map always lives in a project: VIEWER reads, EDITOR creates, saves,
duplicates and deletes. The row holds the name, the spec and a concurrency token.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import (
    Authorized,
    get_active_user,
    get_db,
    require_map,
    resolve_body_project,
)
from pypsa_app.backend.api.ratelimit import rate_limit_expensive
from pypsa_app.backend.models import MapDocument, User
from pypsa_app.backend.schemas.maps import (
    MapCreate,
    MapLayerRender,
    MapLayerRenderBody,
    MapListItem,
    MapResponse,
    MapSources,
    MapUpdate,
)
from pypsa_app.backend.services.maps import document
from pypsa_app.backend.services.maps.render import map_sources, render_layer

router = APIRouter()


@router.get("/")
def list_maps(
    request: Request,
    project_id: Annotated[UUID, Query(description="The project whose maps to list")],
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> list[MapListItem]:
    """The project's maps, newest first."""
    access = resolve_body_project(db, user, project_id, request=request)
    return document.list_maps(db, access)


@router.post("/", status_code=201)
def create_map(
    body: MapCreate,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> MapResponse:
    """Create a map in a project the caller can edit."""
    access = resolve_body_project(db, user, body.project_id, request=request)
    return document.create_map(db, access, body.name, body.spec)


@router.get("/sources")
def list_sources(
    request: Request,
    project_id: Annotated[UUID, Query(description="The project to list sources of")],
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> MapSources:
    """The ready networks and the grid or geometry files a layer can read."""
    access = resolve_body_project(db, user, project_id, request=request)
    return map_sources(db, access.project)


@router.post("/layers/render", dependencies=[Depends(rate_limit_expensive)])
async def render_map_layer(
    body: MapLayerRenderBody,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> MapLayerRender:
    """Draw one layer with the hash of its source.

    `missing` with the path for a source that is gone. A file the hub cannot
    serve yet answers the files door's status, as `/charts/render` does: 409
    for remote, filling and live, 413 for too_large.
    """
    access = resolve_body_project(db, user, body.project_id, request=request)
    return await render_layer(db, access.project, body.layer)


@router.get("/{map_id}")
def get_map(
    auth: Annotated[Authorized[MapDocument], Depends(require_map)],
) -> MapResponse:
    return document.map_response(auth.model)


@router.put("/{map_id}")
def save_map(
    body: MapUpdate,
    auth: Annotated[Authorized[MapDocument], Depends(require_map)],
    db: Annotated[Session, Depends(get_db)],
) -> MapResponse:
    """Replace the whole document, refusing a write based on a replaced version.

    The 409 carries the current map. A rename is a PUT with ``name`` only.
    """
    return document.save_map(
        db,
        auth.access,
        auth.model,
        expected=body.updated_at,
        name=body.name,
        spec=body.spec,
    )


@router.post("/{map_id}/duplicate", status_code=201)
def duplicate_map(
    auth: Annotated[Authorized[MapDocument], Depends(require_map)],
    db: Annotated[Session, Depends(get_db)],
) -> MapResponse:
    return document.duplicate_map(db, auth.access, auth.model)


@router.delete("/{map_id}", status_code=204)
def delete_map(
    auth: Annotated[Authorized[MapDocument], Depends(require_map)],
    db: Annotated[Session, Depends(get_db)],
) -> Response:
    document.delete_map(db, auth.access, auth.model)
    return Response(status_code=204)
