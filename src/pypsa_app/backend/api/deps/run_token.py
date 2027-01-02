"""Run-token dependencies: bearer-token callers and the store routes' dual caller."""

from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps.access import resolve_body_project
from pypsa_app.backend.api.deps.auth import get_current_user_optional
from pypsa_app.backend.api.deps.db import get_db
from pypsa_app.backend.errors import (
    ForbiddenError,
    UnauthenticatedError,
    UnprocessableError,
)
from pypsa_app.backend.models import ProjectRole, User
from pypsa_app.backend.models.base import utcnow
from pypsa_app.backend.services.access.policy import Access, require
from pypsa_app.backend.services.accounts.auth import require_active
from pypsa_app.backend.services.runs.tokens import RunGrant, resolve_run_token


def get_run_grant_optional(
    request: Request, db: Annotated[Session, Depends(get_db)]
) -> RunGrant | None:
    """Return the grant of the request's run token, None without a valid one."""
    if not hasattr(request.state, "run_grant"):
        token = _bearer_token(request)
        request.state.run_grant = (
            resolve_run_token(db, token, now=utcnow()) if token else None
        )
    return request.state.run_grant


def _bearer_token(request: Request) -> str:
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    return token if scheme.lower() == "bearer" else ""


def require_run_token(
    request: Request, db: Annotated[Session, Depends(get_db)]
) -> RunGrant:
    """Return the grant of the run whose bearer token the request carries.

    Raises 401 on a missing, unknown or expired token.
    """
    if not _bearer_token(request):
        msg = "missing run token"
        raise UnauthenticatedError(msg)
    grant = get_run_grant_optional(request, db)
    if grant is None:
        msg = "unknown or expired run token"
        raise UnauthenticatedError(msg)
    return grant


FOREIGN_PROJECT_MSG = "the run token belongs to another project"


@dataclass
class StoreCaller:
    """Who reaches a store route: a run (token) or a user (session).

    ``project_id`` is the run's project, or the path's project for a session;
    a session on a route without a project in its path leaves it None.
    """

    project_id: UUID | None
    run_id: UUID | None
    user: User | None
    access: Access | None = None


def require_run_token_or_session(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User | None, Depends(get_current_user_optional)],
) -> StoreCaller:
    """Resolve a run token against the path's project, else a session.

    A token for another project is 403. A session needs viewer on the path's
    project to read and editor to write.
    """
    path_project = request.path_params.get("project_id")
    path_id = UUID(str(path_project)) if path_project is not None else None
    if request.headers.get("Authorization"):
        grant = require_run_token(request, db)
        if path_id is not None and grant.project_id != path_id:
            raise ForbiddenError(FOREIGN_PROJECT_MSG)
        return StoreCaller(grant.project_id, grant.run_id, None)
    user = require_active(user)
    if path_id is None:
        return StoreCaller(None, None, user)
    access = resolve_body_project(db, user, path_id, request=request)
    require(
        access, ProjectRole.VIEWER if request.method == "GET" else ProjectRole.EDITOR
    )
    return StoreCaller(path_id, None, user, access)


def require_store_upload(
    request: Request,
    db: Session,
    caller: StoreCaller,
    project_id: UUID | None,
) -> UUID:
    """Return the project the upload is authorized for.

    A session needs edit rights on the body's project. A run passes unless its
    body names a project other than the token's (403).
    """
    if caller.run_id is not None:
        if project_id is not None and project_id != caller.project_id:
            raise ForbiddenError(FOREIGN_PROJECT_MSG)
        assert caller.project_id is not None  # noqa: S101
        return caller.project_id
    if project_id is None or caller.user is None:
        msg = "a session upload names its project_id"
        raise UnprocessableError(msg)
    access = resolve_body_project(db, caller.user, project_id, request=request)
    require(access, ProjectRole.EDITOR)
    return project_id
