"""A project's documents: reports, maps, charts and tables, with their versions."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import Authorized, get_db, require_project
from pypsa_app.backend.api.ratelimit import enforce_expensive
from pypsa_app.backend.models import Project
from pypsa_app.backend.schemas.documents import (
    ChartDocumentSave,
    DocumentCreate,
    DocumentKind,
    DocumentListItem,
    DocumentResponse,
    DocumentSave,
    VersionInfo,
)
from pypsa_app.backend.services.documents import service

router = APIRouter()

Db = Annotated[Session, Depends(get_db)]


@router.get("/{project_id}/documents")
def list_documents(
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Db,
    kind: Annotated[DocumentKind, Query()],
) -> list[DocumentListItem]:
    """Return the project's documents of one kind, most recently saved first."""
    return service.list_documents(db, auth.access, kind)


@router.post("/{project_id}/documents", status_code=201)
def create_document(
    body: DocumentCreate,
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Db,
) -> DocumentResponse:
    """Create a document; without a body it starts from the kind's empty one."""
    return service.create(db, auth.access, body.kind, body.name, body.body)


@router.get("/{project_id}/documents/{document_id}")
def get_document(
    document_id: UUID,
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Db,
    version: Annotated[int | None, Query(ge=1)] = None,
) -> DocumentResponse:
    """Return the document at `version`, the newest by default."""
    return service.read(db, auth.access, document_id, version)


@router.put("/{project_id}/documents/{document_id}")
def save_document(
    request: Request,
    document_id: UUID,
    body: DocumentSave,
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Db,
) -> DocumentResponse:
    """Save a name, a body or both, made from `version`.

    A newer version answers 409 with the current document.
    """
    # A board showing the chart draws the new body before it is saved.
    if isinstance(body, ChartDocumentSave) and body.body is not None:
        enforce_expensive(request, auth.user)
    return service.save(
        db,
        auth.access,
        document_id,
        kind=body.kind,
        version=body.version,
        name=body.name,
        body=body.body,
        autosave=body.autosave,
    )


@router.delete("/{project_id}/documents/{document_id}", status_code=204)
def delete_document(
    document_id: UUID,
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Db,
) -> Response:
    service.delete(db, auth.access, document_id)
    return Response(status_code=204)


@router.get("/{project_id}/documents/{document_id}/versions")
def list_versions(
    document_id: UUID,
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Db,
) -> list[VersionInfo]:
    """Return the document's versions, newest first."""
    return service.versions(db, auth.access, document_id)


@router.post("/{project_id}/documents/{document_id}/versions/{number}/restore")
def restore_version(
    document_id: UUID,
    number: int,
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Db,
) -> DocumentResponse:
    """Append an old version's body as the newest version."""
    return service.restore(db, auth.access, document_id, number)


@router.post("/{project_id}/documents/{document_id}/duplicate", status_code=201)
def duplicate_document(
    document_id: UUID,
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Db,
) -> DocumentResponse:
    return service.duplicate(db, auth.access, document_id)


@router.post("/{project_id}/documents/{document_id}/keep")
def keep_document(
    document_id: UUID,
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Db,
) -> DocumentResponse:
    """List a document made in a chat, so it stays when the chat is deleted."""
    return service.keep(db, auth.access, document_id)
