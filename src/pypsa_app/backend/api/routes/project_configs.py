"""Project config routes, mounted under `/projects`."""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import Authorized, get_db, require_project
from pypsa_app.backend.models import Config, Project
from pypsa_app.backend.schemas.config import (
    ConfigCreate,
    ConfigDetail,
    ConfigListResponse,
    ConfigRename,
    DraftWrite,
    RevisionCreate,
    RevisionDetail,
    RevisionListResponse,
    RevisionSummary,
)
from pypsa_app.backend.services.configs import service, views

router = APIRouter()


def require_config(
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
    config_id: str,
) -> Config:
    """The project's config at `config_id` (an id or a name), or 404."""
    return service.find_config(db, auth.model, config_id)


ConfigRef = Annotated[Config, Depends(require_config)]


@router.get("/{project_id}/configs")
def list_project_configs(
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
) -> ConfigListResponse:
    """List the project's configs by name."""
    return views.list_summaries(db, auth.access)


@router.post("/{project_id}/configs", status_code=201)
def create_project_config(
    body: ConfigCreate,
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
) -> ConfigDetail:
    """Create a config with an empty draft over the workflow default or a config."""
    return views.create(db, auth.access, body.name, body.based_on)


@router.get("/{project_id}/configs/{config_id}")
def get_project_config(
    config: ConfigRef,
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
) -> ConfigDetail:
    """A config's draft change set, its authors and the resolved values."""
    return views.detail(db, auth.access, config)


@router.patch("/{project_id}/configs/{config_id}")
def rename_project_config(
    body: ConfigRename,
    config: ConfigRef,
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
) -> ConfigDetail:
    """Rename a config."""
    return views.rename(db, auth.access, config, body.name)


@router.delete("/{project_id}/configs/{config_id}", status_code=204)
def delete_project_config(
    config: ConfigRef,
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
) -> None:
    """Delete a config unless a run pins it or another config is based on it."""
    service.delete_config(db, auth.access, config)


@router.patch("/{project_id}/configs/{config_id}/draft")
def write_project_config_draft(
    body: DraftWrite,
    config: ConfigRef,
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
) -> ConfigDetail:
    """Set and unset paths of the draft as one atomic batch."""
    return views.write_draft(db, auth.access, config, body.changes)


@router.post("/{project_id}/configs/{config_id}/revisions", status_code=201)
def save_project_config_revision(
    body: RevisionCreate,
    config: ConfigRef,
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
) -> RevisionSummary:
    """Save the draft as the next immutable version."""
    return views.save_version(db, auth.access, config, body.note)


@router.get("/{project_id}/configs/{config_id}/revisions")
def list_project_config_revisions(
    config: ConfigRef,
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
) -> RevisionListResponse:
    """A config's saved versions, oldest first."""
    return views.revision_summaries(db, auth.access, config)


@router.get("/{project_id}/configs/{config_id}/revisions/{number}")
def get_project_config_revision(
    number: int,
    config: ConfigRef,
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
) -> RevisionDetail:
    """One saved version with its change set and resolved values."""
    return views.revision_detail(db, auth.access, config, number)


__all__ = ["router"]
