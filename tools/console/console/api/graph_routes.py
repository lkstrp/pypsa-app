"""The stored context graph definitions and sessions' walks through them."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Path, Request

# FastAPI reads the return annotations at runtime.
from console.api.session_walk import SessionWalk, build_walk, definition_hash
from console.store.graphs import GraphDefinition, GraphVersion  # noqa: TC001

_NOT_FOUND = 404

router = APIRouter()


@router.get("/api/graph/definitions")
def list_graph_definitions(request: Request) -> list[GraphVersion]:
    return request.app.state.graphs.list()


@router.get("/api/graph/definitions/{hash}")
def get_graph_definition(
    digest: Annotated[str, Path(alias="hash")], request: Request
) -> GraphDefinition:
    definition = request.app.state.graphs.get(digest)
    if definition is None:
        raise HTTPException(status_code=_NOT_FOUND, detail="unknown graph definition")
    return definition


@router.get("/api/sessions/{session_id}/walk")
def get_session_walk(session_id: str, request: Request) -> SessionWalk:
    spans = request.app.state.store.spans_for_session(session_id)
    digest = definition_hash(spans)
    definition = request.app.state.graphs.get(digest) if digest else None
    return build_walk(session_id, spans, definition)
