"""A project's charts and the places that show them, read by address."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import Authorized, get_db, require_project
from pypsa_app.backend.models import Project
from pypsa_app.backend.schemas.documents import DocumentUse
from pypsa_app.backend.schemas.pointers import ResolvedChart
from pypsa_app.backend.services import pointers

router = APIRouter()


@router.get("/{project_id}/charts/by-address")
def get_chart_by_address(
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
    address: Annotated[str, Query()],
) -> ResolvedChart:
    """Return the chart an address shows, also one hidden on its board."""
    return pointers.resolve_chart(db, auth.access, address, draw_hidden=True)


@router.get("/{project_id}/uses")
def get_uses(
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
    address: Annotated[str, Query()],
    session_id: Annotated[UUID | None, Query()] = None,
) -> list[DocumentUse]:
    """Return the places showing what an address shows, without chat `session_id`."""
    return pointers.uses_of(db, auth.access, address, session_id=session_id)
