"""Authorization dependencies: resources resolved with the caller's access to them."""

from dataclasses import dataclass
from pathlib import Path as FsPath
from typing import Annotated, cast
from uuid import UUID

from fastapi import Depends, Path, Query, Request
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps.auth import get_active_user, require_admin
from pypsa_app.backend.api.deps.db import get_db
from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.models import (
    AgentSession,
    ComputeBackendRow,
    MapDocument,
    Project,
    Report,
    Run,
    User,
)
from pypsa_app.backend.services.access.policy import Access
from pypsa_app.backend.services.access.resolve import (
    load_project_for_access,
    resolve_access,
)
from pypsa_app.backend.services.assistant.session import get_own_session
from pypsa_app.backend.services.maps.document import load_map
from pypsa_app.backend.services.networks.records import require_network
from pypsa_app.backend.services.reports.document import load_report
from pypsa_app.backend.services.runs.queries import load_run


@dataclass
class Authorized[T]:
    """Bundle of a resource, the authenticated user, and how they reached it."""

    model: T
    user: User
    access: Access


def _http_access(
    request: Request, user: User, project: Project | None, *, not_found: str
) -> Access:
    """Return the project ladder under this request, audited as ``METHOD path``.

    Every method but GET, HEAD and OPTIONS counts as a write.
    """
    return resolve_access(
        user,
        project,
        not_found=not_found,
        action=f"{request.method} {request.url.path}",
        write=request.method not in {"GET", "HEAD", "OPTIONS"},
    )


def require_project(
    request: Request,
    project_id: UUID = Path(..., description="Project UUID"),
    db: Session = Depends(get_db),
    user: User = Depends(get_active_user),
) -> Authorized[Project]:
    """Authenticate, fetch the project, resolve the caller's access to it."""
    project = load_project_for_access(db, project_id)
    access = _http_access(request, user, project, not_found="Project not found")
    return Authorized(model=cast("Project", project), user=user, access=access)


NetworkPath = Annotated[
    str, Query(description="The network record's path inside the project's workdir")
]


def require_record(
    auth: Annotated[Authorized[Project], Depends(require_project)], path: NetworkPath
) -> FsPath:
    """Return the record directory of the network at `path`, or 404."""
    return require_network(auth.model, path)


RecordDir = Annotated[FsPath, Depends(require_record)]


def require_editable_session(
    request: Request,
    session_id: UUID = Path(...),
    db: Session = Depends(get_db),
    user: User = Depends(get_active_user),
) -> Authorized[AgentSession]:
    """Return the caller's own session with their access to its project."""
    session = get_own_session(db, user, session_id)
    access = _http_access(request, user, session.project, not_found="Session not found")
    return Authorized(model=session, user=user, access=access)


def resolve_body_project(
    db: Session, user: User, project_id: UUID, *, request: Request
) -> Access:
    """Return the access to the project a required body field names."""
    project = load_project_for_access(db, project_id)
    return _http_access(request, user, project, not_found="Project not found")


def require_map(
    request: Request,
    map_id: UUID = Path(..., description="Map UUID"),
    db: Session = Depends(get_db),
    user: User = Depends(get_active_user),
) -> Authorized[MapDocument]:
    """Authenticate, fetch the map, resolve access on its project."""
    document = load_map(db, map_id)
    if document is None:
        msg = "Map not found"
        raise NotFoundError(msg)
    access = _http_access(request, user, document.project, not_found="Map not found")
    return Authorized(model=document, user=user, access=access)


def require_report(
    request: Request,
    report_id: UUID = Path(..., description="Report UUID"),
    db: Session = Depends(get_db),
    user: User = Depends(get_active_user),
) -> Authorized[Report]:
    """Authenticate, fetch the report, resolve access on its project.

    Its role follows its project's alone, not the networks it references.
    """
    report = load_report(db, report_id)
    if report is None:
        msg = "Report not found"
        raise NotFoundError(msg)
    access = _http_access(request, user, report.project, not_found="Report not found")
    return Authorized(model=report, user=user, access=access)


def require_run(
    request: Request,
    run_id: UUID = Path(..., description="Run UUID"),
    db: Session = Depends(get_db),
    user: User = Depends(get_active_user),
) -> Authorized[Run]:
    """Authenticate, fetch the run, resolve access on its project.

    404 for a missing run and for one whose project the caller has no role on.
    """
    run = load_run(db, run_id)
    if run is None:
        msg = "Run not found"
        raise NotFoundError(msg)
    access = _http_access(request, user, run.project, not_found="Run not found")
    return Authorized(model=run, user=user, access=access)


def admin_backend(
    backend_id: UUID = Path(..., description="Backend UUID"),
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),  # noqa: ARG001 admin gate runs before the lookup
) -> ComputeBackendRow:
    """Fetch a backend by ID for an admin. 404 if missing.

    The admin gate runs first, so a non-admin gets 403 whether or not it exists.
    """
    backend = db.get(ComputeBackendRow, backend_id)
    if not backend:
        msg = "Backend not found"
        raise NotFoundError(msg)
    return backend


def admin_user(
    user_id: UUID = Path(..., description="User UUID"),
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),  # noqa: ARG001 admin gate runs before the lookup
) -> User:
    """Fetch a user by ID for an admin. 404 if missing."""
    user = db.get(User, user_id)
    if not user:
        msg = "User not found"
        raise NotFoundError(msg)
    return user
