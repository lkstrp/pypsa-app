"""Stateless table renders of an inline definition over a project's paths."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_active_user, get_db, resolve_body_project
from pypsa_app.backend.api.ratelimit import rate_limit_expensive
from pypsa_app.backend.models import User
from pypsa_app.backend.schemas.tables import TableRenderBody, TableRenderResponse
from pypsa_app.backend.services.tables.render import render_table_request

router = APIRouter()


@router.post(
    "/tables/render",
    dependencies=[Depends(rate_limit_expensive)],
)
async def render_table_route(
    body: TableRenderBody,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> TableRenderResponse:
    """Draw a table definition fresh from the networks' records or an input file.

    404 for an unknown project, one the caller may not view, or a network path
    that is no record in it. 422 for a query the data cannot answer. A file the
    hub cannot serve is answered with the files door's status and body.
    """
    access = resolve_body_project(db, user, body.project_id, request=request)
    return await render_table_request(db, access.project, body.definition)
