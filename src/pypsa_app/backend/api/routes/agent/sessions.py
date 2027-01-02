"""Assistant chat sessions.

Private to their creator, everyone else including admins gets 404 on the
ordinary routes.
"""

import logging
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from pypsa_app.backend.api.deps import (
    Authorized,
    get_active_user,
    get_db,
    get_session_log,
    release_db,
    require_editable_session,
    resolve_body_project,
    stream_gate,
)
from pypsa_app.backend.api.ratelimit import rate_limit_expensive
from pypsa_app.backend.api.sse import EventStreamResponse
from pypsa_app.backend.models import AgentSession, User
from pypsa_app.backend.schemas.agent import (
    ActiveVersionRequest,
    AgentCancelResponse,
    AgentMessageCreate,
    AgentSessionCreate,
    AgentSessionSummary,
    AgentSessionUpdate,
    AgentSessionView,
    SessionStudyResponse,
    TurnStartedResponse,
    TurnUndoResponse,
)
from pypsa_app.backend.schemas.agent_fork import (
    AgentSessionForkCreate,
    AgentSessionForkResponse,
)
from pypsa_app.backend.schemas.common import FILTER_Q_MAX
from pypsa_app.backend.schemas.session_events import WireFrame
from pypsa_app.backend.services.assistant.announce import (
    announce_messages,
    announce_session,
    announce_turn_opened,
)
from pypsa_app.backend.services.assistant.fork import fork_response, fork_session
from pypsa_app.backend.services.assistant.session import (
    create_session as create_session_row,
)
from pypsa_app.backend.services.assistant.session import (
    delete_agent_session,
    get_own_session,
    list_own_sessions,
    request_cancel,
)
from pypsa_app.backend.services.assistant.session import (
    update_session as update_session_row,
)
from pypsa_app.backend.services.assistant.session_log import SessionLog
from pypsa_app.backend.services.assistant.session_stream import open_session_stream
from pypsa_app.backend.services.assistant.session_view import (
    session_summaries,
    session_view,
)
from pypsa_app.backend.services.assistant.turn_open import (
    start_interactive_turn,
    start_regenerate_turn,
)
from pypsa_app.backend.services.assistant.turn_undo import undo_turn
from pypsa_app.backend.services.assistant.versions import (
    set_active_version,
)
from pypsa_app.backend.services.study.view import session_study

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/sessions/")
def list_sessions(
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
    filter_q: Annotated[
        str | None, Query(max_length=FILTER_Q_MAX, description="JSON filter AST")
    ] = None,
) -> list[AgentSessionSummary]:
    return session_summaries(db, list_own_sessions(db, user, filter_q))


@router.get("/sessions/{session_id}")
async def get_session(
    session_id: uuid.UUID,  # noqa: ARG001 path param the session dependency resolves
    db: Annotated[Session, Depends(get_db)],
    auth: Annotated[Authorized[AgentSession], Depends(require_editable_session)],
    log: Annotated[SessionLog, Depends(get_session_log)],
) -> AgentSessionView:
    return await session_view(log, db, auth.model)


@router.get("/sessions/{session_id}/study")
def get_session_study(
    session_id: uuid.UUID,  # noqa: ARG001 path param the session dependency resolves
    db: Annotated[Session, Depends(get_db)],
    auth: Annotated[Authorized[AgentSession], Depends(require_editable_session)],
) -> SessionStudyResponse:
    """Return the session's open study with its stored bundle review, or null."""
    return session_study(db, auth.model)


@router.post("/sessions/", status_code=201)
async def create_session(
    body: AgentSessionCreate,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
    log: Annotated[SessionLog, Depends(get_session_log)],
) -> AgentSessionView:
    """Create a session in ``body.project_id``, which requires EDITOR there.

    A viewer of it gets 403, a stranger's project id gets 404.
    """
    access = await run_in_threadpool(
        resolve_body_project, db, user, body.project_id, request=request
    )
    session = await run_in_threadpool(create_session_row, db, access, body)
    return await session_view(log, db, session)


@router.patch("/sessions/{session_id}")
async def update_session(
    session_id: uuid.UUID,
    body: AgentSessionUpdate,
    db: Annotated[Session, Depends(get_db)],
    auth: Annotated[Authorized[AgentSession], Depends(require_editable_session)],
    log: Annotated[SessionLog, Depends(get_session_log)],
) -> AgentSessionView:
    session = await run_in_threadpool(update_session_row, db, auth.model, body)
    await announce_session(log, session_id)
    return await session_view(log, db, session)


@router.delete("/sessions/{session_id}", status_code=204)
def delete_session(
    session_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> None:
    delete_agent_session(get_own_session(db, user, session_id), db)


@router.post("/sessions/{session_id}/messages")
async def post_message(
    body: AgentMessageCreate,
    db: Annotated[Session, Depends(get_db)],
    auth: Annotated[Authorized[AgentSession], Depends(require_editable_session)],
    log: Annotated[SessionLog, Depends(get_session_log)],
) -> TurnStartedResponse:
    """Queue a turn for the message, the worker runs it.

    Demands EDITOR on the session's project, so a demoted owner gets 403.
    """
    started = await run_in_threadpool(
        start_interactive_turn,
        db,
        auth.access,
        auth.model,
        body.content,
        context=body.context,
        answers=body.answers,
    )
    await announce_turn_opened(log, started.message_id)
    return started


@router.post(
    "/sessions/{session_id}/fork",
    status_code=201,
    dependencies=[Depends(rate_limit_expensive)],
)
async def fork(
    body: AgentSessionForkCreate,
    db: Annotated[Session, Depends(get_db)],
    auth: Annotated[Authorized[AgentSession], Depends(require_editable_session)],
    log: Annotated[SessionLog, Depends(get_session_log)],
) -> AgentSessionForkResponse:
    """Branch the session at ``body.message_id`` into a new session.

    The new session runs on a copy of its project, VIEWER or above on it.

    Forking at a user message queues the reply turn, ``message_id`` names it.
    """
    result = await run_in_threadpool(
        fork_session, db, auth.access, auth.user, auth.model, body.message_id
    )
    if result.message_id is not None:
        await announce_turn_opened(log, result.message_id)
    return await fork_response(log, db, auth.user, result)


@router.post("/sessions/{session_id}/messages/{message_id}/regenerate")
async def regenerate_message(
    session_id: uuid.UUID,  # noqa: ARG001 path param the session dependency resolves
    message_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    auth: Annotated[Authorized[AgentSession], Depends(require_editable_session)],
    log: Annotated[SessionLog, Depends(get_session_log)],
) -> TurnStartedResponse:
    """Answer the session's last prompt again as a new version of its last reply.

    It is queued like `post_message`.
    """
    started = await run_in_threadpool(
        start_regenerate_turn, db, auth.access, auth.model, message_id
    )
    await announce_messages(log, [message_id, started.message_id])
    return started


@router.post("/sessions/{session_id}/messages/{message_id}/undo")
async def undo_message(
    session_id: uuid.UUID,
    message_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    auth: Annotated[Authorized[AgentSession], Depends(require_editable_session)],
    log: Annotated[SessionLog, Depends(get_session_log)],
) -> TurnUndoResponse:
    """Undo the last reply's changes, once: 409 for any other turn or a repeat."""
    result = await run_in_threadpool(undo_turn, db, auth.access, session_id, message_id)
    await announce_messages(log, [message_id])
    return result


@router.put(
    "/sessions/{session_id}/messages/{message_id}/active-version", status_code=204
)
async def put_active_version(
    session_id: uuid.UUID,  # noqa: ARG001 path param the session dependency resolves
    message_id: uuid.UUID,
    body: ActiveVersionRequest,
    db: Annotated[Session, Depends(get_db)],
    auth: Annotated[Authorized[AgentSession], Depends(require_editable_session)],
    log: Annotated[SessionLog, Depends(get_session_log)],
) -> Response:
    """Switch the last reply to its ``body.index``-th completed version."""
    flipped = await run_in_threadpool(
        set_active_version, db, auth.access, auth.model, message_id, body.index
    )
    await announce_messages(log, flipped)
    return Response(status_code=204)


@router.get(
    "/sessions/{session_id}/stream",
    response_class=EventStreamResponse,
    responses={200: {"model": WireFrame}},
)
async def stream_session(
    request: Request,
    session_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    auth: Annotated[Authorized[AgentSession], Depends(require_editable_session)],
    log: Annotated[SessionLog, Depends(get_session_log)],
) -> EventStreamResponse:
    """SSE for the whole session, every frame after the log head at connect.

    Open this stream before reading the view, then drop frames up to its ``seq``.
    """
    gate = stream_gate(request, auth.user.id, auth.model.project_id)
    await run_in_threadpool(release_db, db)
    return EventStreamResponse(await open_session_stream(log, session_id, gate))


@router.post("/sessions/{session_id}/cancel")
async def cancel(
    session_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
    log: Annotated[SessionLog, Depends(get_session_log)],
) -> AgentCancelResponse:
    """Flag the session's open turn, its worker stops it within seconds."""

    def flag() -> tuple[AgentCancelResponse, list[uuid.UUID]]:
        return request_cancel(db, get_own_session(db, user, session_id))

    response, settled = await run_in_threadpool(flag)
    await announce_messages(log, settled)
    return response
