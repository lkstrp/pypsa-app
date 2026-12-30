"""A project's files at a point in time: a listing and the redirect to a file."""

import time
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import (
    Authorized,
    get_current_user_optional,
    get_db,
    require_project,
)
from pypsa_app.backend.api.ratelimit import rate_limit_expensive
from pypsa_app.backend.filehost.tokens import LinkAs
from pypsa_app.backend.models import Project, User
from pypsa_app.backend.schemas.project_files import (
    ProjectFilesListing,
    RunFileComparison,
)
from pypsa_app.backend.services.projects.file_links import (
    compare_run_file,
    list_files,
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


@router.get("/{project_id}/run-file")
async def compare_with_run(
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
    path: Annotated[str, Query(max_length=1024, description="Project-relative file")],
    run_id: Annotated[uuid.UUID, Query(description="A run of this project")],
) -> RunFileComparison:
    """Say whether a run's kept version of a file differs from the current file."""
    return await compare_run_file(db, auth, path, run_id)


async def limit_zip(
    request: Request,
    user: Annotated[User | None, Depends(get_current_user_optional)],
    as_: Annotated[LinkAs, Query(alias="as")] = "download",
) -> None:
    """Count only zip links against the expensive tier."""
    if as_ == "zip":
        await rate_limit_expensive(request, user)


@router.get(
    "/{project_id}/files/{path:path}",
    status_code=307,
    dependencies=[Depends(limit_zip)],
)
async def redirect_to_file(
    request: Request,
    path: Annotated[str, Path(max_length=1024)],
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
    at: Annotated[str, Query(description="'', 'v<N>' or 'run:<id>'")] = "",
    as_: Annotated[LinkAs, Query(alias="as")] = "download",
) -> RedirectResponse:
    """Redirect to the file's URL on the file host."""
    now = time.time()
    link = await mint_url(
        db,
        auth,
        path,
        at=at,
        as_=as_,
        origin=request.app.state.file_host_origin,
        now=now,
    )
    headers: dict[str, str] = {"X-File-Source": link.source}
    if link.source == "version":
        # A current file's URL pins its stat, so only a stored version is cacheable.
        max_age = max(0, link.window_end - int(now))
        headers["Cache-Control"] = f"private, max-age={max_age}"
    return RedirectResponse(link.url, status_code=307, headers=headers)
