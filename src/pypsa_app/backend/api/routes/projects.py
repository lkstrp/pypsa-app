"""Project routes. A project owns its contents, so deleting one takes them with it.

`local_router` carries the two routes that only make sense on the user's own
machine, adopting a directory as a project and browsing the filesystem to find
one. Server mode never mounts it.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Form, Query, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from pypsa_app.backend.api.deps import (
    Authorized,
    ScratchDir,
    get_active_user,
    get_db,
    release_db,
    require_project,
)
from pypsa_app.backend.api.ratelimit import rate_limit_expensive
from pypsa_app.backend.api.streaming import (
    iter_upload_file,
)
from pypsa_app.backend.models import Project, User
from pypsa_app.backend.schemas.common import FilteredListParams, MessageResponse
from pypsa_app.backend.schemas.limits import PATH_MAX
from pypsa_app.backend.schemas.project import (
    DirectoryListingResponse,
    ProjectContentsResponse,
    ProjectCreate,
    ProjectListResponse,
    ProjectOpenFileRequest,
    ProjectRegisterRequest,
    ProjectResponse,
    ProjectUpdate,
    WorkdirEntryResponse,
    WorkflowStatusResponse,
)
from pypsa_app.backend.services.assistant.session_view import session_summaries
from pypsa_app.backend.services.projects import delete
from pypsa_app.backend.services.projects.history_bundle import (
    MEDIA_TYPE as BUNDLE_MEDIA_TYPE,
)
from pypsa_app.backend.services.projects.history_bundle import (
    bundle_response,
)
from pypsa_app.backend.services.projects.listing import list_projects_page
from pypsa_app.backend.services.projects.local import (
    browse_directory,
    open_network_file,
    register_project_dir,
)
from pypsa_app.backend.services.projects.project import (
    create_project,
    creation_model,
    owner_project_response,
    project_contents_response,
    project_response,
    update_project,
)
from pypsa_app.backend.services.projects.workdir import (
    upload_workdir_file,
)
from pypsa_app.backend.services.projects.workflow import (
    workflow_status,
)

router = APIRouter()
local_router = APIRouter()


@router.get("/")
def list_projects(
    filters: Annotated[FilteredListParams, Query()],
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> ProjectListResponse:
    """List projects with pagination and optional filtering."""
    return list_projects_page(db, user, filters)


@router.post("/", status_code=201)
def create_project_endpoint(
    body: ProjectCreate,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> ProjectResponse:
    """Create a project owned by the caller.

    An absent or null ``name`` assigns the next free "Untitled project N". An
    absent ``model`` binds ``default_model``, an explicit null binds none, an
    unknown id is a 422 listing the registry ids.
    """
    model_id = creation_model(body.model, given="model" in body.model_fields_set)
    project = create_project(
        db, user, body.name, description=body.description, model_id=model_id
    )
    return owner_project_response(project, user)


@router.get("/{project_id}")
def get_project(
    auth: Annotated[Authorized[Project], Depends(require_project)],
) -> ProjectResponse:
    """Get a project by ID."""
    return project_response(auth.model, auth.access)


@router.get("/{project_id}/contents")
def get_project_contents(
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
) -> ProjectContentsResponse:
    """Everything the project holds, with only the caller's own chats."""
    return project_contents_response(
        db,
        auth.model,
        auth.user,
        lambda sessions: session_summaries(db, sessions),
    )


@router.patch("/{project_id}")
def update_project_endpoint(
    body: ProjectUpdate,
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
) -> ProjectResponse:
    """Update project properties. Owner (or admin) only."""
    project = update_project(db, auth.access, body)
    return project_response(project, auth.access)


@router.delete("/{project_id}")
async def delete_project(
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
) -> MessageResponse:
    """Delete a project and everything in it.

    A registered project's directory is the user's, so deleting one removes
    the rows and the app-owned `.pypsa-app/` inside it, nothing else.

    Each run's final usage is recorded first. When that fails for a run, the
    delete is refused with a 503 and the project stays, its live runs and turns
    cancelled.
    """
    return await delete.delete_project(db, auth.access)


@local_router.post("/register", status_code=201)
async def register_project(
    body: ProjectRegisterRequest,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> ProjectResponse:
    """Adopt a local directory that is already a checkout as a project."""
    project = await run_in_threadpool(register_project_dir, db, body.path, user)
    return owner_project_response(project, user)


@local_router.post("/open-file", status_code=201)
async def open_project_file(
    body: ProjectOpenFileRequest,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> ProjectResponse:
    """Open one network file from disk as a new project holding a copy of it."""
    project = await run_in_threadpool(open_network_file, db, body.path, user)
    return owner_project_response(project, user)


@local_router.get(
    "/browse",
    dependencies=[Depends(get_active_user)],
)
def browse_directories(
    path: Annotated[
        str | None,
        Query(description="Absolute directory path, default the working directory"),
    ] = None,
) -> DirectoryListingResponse:
    """List the immediate children of a directory, for picking one in the UI."""
    return browse_directory(path)


@router.get("/{project_id}/workflow")
async def get_project_workflow(
    auth: Annotated[Authorized[Project], Depends(require_project)],
) -> WorkflowStatusResponse:
    """Report the project's workflow status."""
    return await workflow_status(auth.model)


@router.get(
    "/{project_id}/history/bundle",
    dependencies=[Depends(rate_limit_expensive)],
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "The project's branch as a git bundle",
            "content": {
                BUNDLE_MEDIA_TYPE: {"schema": {"type": "string", "format": "binary"}}
            },
        }
    },
)
def download_project_history(
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
    scratch_dir: ScratchDir,
) -> StreamingResponse:
    """Download the project's git history as one bundle.

    It holds the project's branch, `pypsa-app/<project slug>`, and needs the
    model's pinned commit in the repository it is fetched into. A project without
    a model gets its full history. 404 for a project that has no history yet.
    """
    project_id = auth.model.id
    release_db(db)
    return bundle_response(project_id, scratch_dir=scratch_dir)


@router.post("/{project_id}/workdir/files", status_code=201)
def upload_project_workdir_file(
    auth: Annotated[Authorized[Project], Depends(require_project)],
    file: UploadFile,
    path: Annotated[
        str, Form(max_length=PATH_MAX, description="Workdir-relative destination")
    ],
    db: Annotated[Session, Depends(get_db)],
) -> WorkdirEntryResponse:
    """Upload a file to a workdir-relative path. Needs a workflow checkout."""
    return upload_workdir_file(db, auth.access, path, iter_upload_file(file))
