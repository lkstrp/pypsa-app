"""Inbox routes under `/api/inbox`: reads and writes stay behind SSO."""

from __future__ import annotations

import asyncio
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel

from console.store.feedback import FeedbackDetail, FeedbackRow  # noqa: TC001 - FastAPI

_NOT_FOUND = 404
_NO_CONTENT = 204
_MEDIA_TYPES = {".png": "image/png", ".jpg": "image/jpeg"}

router = APIRouter(prefix="/api/inbox")


class SeenIn(BaseModel):
    seen: bool


@router.get("")
async def list_inbox(
    request: Request,
    kind: Annotated[Literal["bug", "idea", "other"] | None, Query()] = None,
    service_name: Annotated[str | None, Query()] = None,
    trusted: Annotated[bool | None, Query()] = None,
) -> list[FeedbackRow]:
    rows: list[FeedbackRow] = await asyncio.to_thread(
        request.app.state.feedback.list, kind, service_name, trusted
    )
    linked = await asyncio.to_thread(
        request.app.state.store.sessions_with_spans,
        sorted({row.session_id for row in rows if row.session_id is not None}),
    )
    for row in rows:
        row.has_spans = row.session_id in linked
    return rows


@router.get("/{feedback_id}")
async def get_report(request: Request, feedback_id: str) -> FeedbackDetail:
    detail: FeedbackDetail | None = await asyncio.to_thread(
        request.app.state.feedback.get, feedback_id
    )
    if detail is None:
        raise HTTPException(_NOT_FOUND, "unknown report")
    if detail.session_id is not None:
        detail.has_spans = await asyncio.to_thread(
            request.app.state.store.has_session, str(detail.session_id)
        )
    return detail


@router.get("/{feedback_id}/images/{index}")
async def get_image(request: Request, feedback_id: str, index: int) -> FileResponse:
    path = await asyncio.to_thread(
        request.app.state.feedback.image_path, feedback_id, index
    )
    if path is None or not path.is_file():
        raise HTTPException(_NOT_FOUND, "unknown image")
    return FileResponse(path, media_type=_MEDIA_TYPES.get(path.suffix))


@router.patch("/{feedback_id}")
async def set_seen(request: Request, feedback_id: str, data: SeenIn) -> FeedbackDetail:
    feedback = request.app.state.feedback
    if not await asyncio.to_thread(feedback.set_seen, feedback_id, seen=data.seen):
        raise HTTPException(_NOT_FOUND, "unknown report")
    return await get_report(request, feedback_id)


@router.delete("/{feedback_id}", status_code=_NO_CONTENT)
async def delete_report(request: Request, feedback_id: str) -> Response:
    if not await asyncio.to_thread(request.app.state.feedback.delete, feedback_id):
        raise HTTPException(_NOT_FOUND, "unknown report")
    return Response(status_code=_NO_CONTENT)
