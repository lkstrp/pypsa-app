"""The loaded context graph, for admins.

Under `agent` rather than `admin`, whose router local mode does not mount.
"""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db, require_admin
from pypsa_app.backend.models import User
from pypsa_app.backend.schemas.graph import GraphDefinition
from pypsa_app.backend.services.assistant.node_models import loaded_definition

router = APIRouter()


@router.get("/graph")
def get_graph(
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_admin)],  # noqa: ARG001 auth dependency gates the route
) -> GraphDefinition:
    """Return the graph's nodes, edges and hash."""
    return loaded_definition(db)
