"""Review routes: the weekly queue, labels, failure modes and the persona draft."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Request, Response

from console.api.review import LabelIn, ReviewQueue, persona_draft, review_queue
from console.api.sessions import conversation_of, fresh_record
from console.store.sessions import Label

_NOT_FOUND = 404

router = APIRouter()


@router.get("/api/review")
async def get_review(request: Request) -> ReviewQueue:
    return await asyncio.to_thread(review_queue, request.app.state)


@router.put("/api/sessions/{session_id}/label")
async def put_label(session_id: str, data: LabelIn, request: Request) -> Label:
    state = request.app.state
    if await asyncio.to_thread(fresh_record, state, session_id) is None:
        raise HTTPException(status_code=_NOT_FOUND, detail="unknown session")
    label = Label(**data.model_dump(), labelled_at=datetime.now(UTC).isoformat())
    return state.sessions.put_label(session_id, label)


@router.get("/api/failure-modes")
async def get_failure_modes(request: Request) -> list[str]:
    return request.app.state.sessions.failure_modes()


@router.get(
    "/api/sessions/{session_id}/persona-draft",
    response_class=Response,
    responses={200: {"content": {"text/yaml": {"schema": {"type": "string"}}}}},
)
async def get_persona_draft(session_id: str, request: Request) -> Response:
    state = request.app.state
    record = await asyncio.to_thread(fresh_record, state, session_id)
    if record is None:
        raise HTTPException(status_code=_NOT_FOUND, detail="unknown session")
    conversation = await asyncio.to_thread(conversation_of, state, session_id)
    draft = persona_draft(record, conversation) if conversation else None
    if draft is None:
        raise HTTPException(status_code=_NOT_FOUND, detail="session has no user text")
    return Response(draft, media_type="text/yaml")
