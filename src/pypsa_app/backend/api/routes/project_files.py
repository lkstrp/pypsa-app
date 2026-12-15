"""A project's files at a point in time: listing, batch links and a redirect."""

import time
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import Authorized, get_db, require_project
from pypsa_app.backend.filehost.tokens import LinkAs
from pypsa_app.backend.models import Project
from pypsa_app.backend.schemas.project_files import (
    LinksRequest,
    LinksResponse,
    ProjectFilesListing,
)
from pypsa_app.backend.services.projects.file_links import (
    list_files,
    mint_links,
    mint_url,
)

router = APIRouter()


@router.get("/{project_id}/files")
async def list_project_files(
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
    path: Annotated[
        str, Query(description="Project-relative directory, default the root")
    ] = "",
    at: Annotated[str, Query(description="'', 'v<N>' or 'run:<id>'")] = "",
) -> ProjectFilesListing:
    """List the immediate children of one directory with size, type and digest."""
    return await list_files(db, auth, path, at)


@router.post("/{project_id}/files/links")
async def create_file_links(
    request: Request,
    body: LinksRequest,
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
) -> LinksResponse:
    """A short-lived file-host URL per item, or its error, in order."""
    return await mint_links(
        db,
        auth,
        body.items,
        origin=request.app.state.file_host_origin,
        now=time.time(),
    )


@router.get("/{project_id}/files/{path:path}", status_code=307)
async def redirect_to_file(
    request: Request,
    path: Annotated[str, Path(max_length=1024)],
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
    at: Annotated[str, Query(description="'', 'v<N>' or 'run:<id>'")] = "",
    as_: Annotated[LinkAs, Query(alias="as")] = "download",
) -> RedirectResponse:
    """Redirect to the file's URL on the file host."""
    link = await mint_url(
        db,
        auth,
        path,
        at=at,
        as_=as_,
        origin=request.app.state.file_host_origin,
        now=time.time(),
    )
    return RedirectResponse(
        link.url,
        status_code=307,
        headers={"Cache-Control": "no-store", "X-File-Source": link.source},
    )
