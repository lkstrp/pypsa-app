"""Streaming routes release the request's database session before the stream opens.

Yield-dependency teardown runs only once the response ends, which for a stream is
the client's disconnect. A session still held there pins a pooled connection,
idle in transaction, for as long as the tab or the log tail stays open.
"""

from collections.abc import Iterator

import httpx
import pytest
from fastapi import APIRouter, FastAPI
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.api.routes.runs import router as runs_router
from pypsa_app.backend.models import AgentSession, RunStatus
from pypsa_app.backend.services.runs import storage
from tests.backend.api.routes.agent.helpers import AGENT_PREFIX
from tests.backend.api.routes.runs.helpers import add_run
from tests.support.streaming_asgi import StreamingASGITransport
from tests.support.users import add_project, admin_user


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((agent_router, AGENT_PREFIX), (runs_router, "/runs"))


@pytest.fixture
def opened(app: FastAPI) -> list[Session]:
    """Every session the request's `get_db` dependency yields, in order."""
    sessions: list[Session] = []

    def _recording_get_db() -> Iterator[Session]:
        inner = get_db()
        session = next(inner)
        sessions.append(session)
        try:
            yield session
        finally:
            inner.close()

    app.dependency_overrides[get_db] = _recording_get_db
    return sessions


def _session_stream_url(db: Session) -> str:
    user = admin_user(db)
    session = AgentSession(user_id=user.id, project_id=add_project(db, user).id)
    db.add(session)
    db.commit()
    return f"{AGENT_PREFIX}/sessions/{session.id}/stream"


def _run_logs_url(db: Session, output_format: str | None) -> str:
    run = add_run(db, add_project(db, admin_user(db)), status=RunStatus.RUNNING)
    storage.append_console(run.id, "line one\nline two\n")
    query = f"?format={output_format}" if output_format else ""
    return f"/runs/{run.id}/logs{query}"


@pytest.mark.parametrize("stream", ["session", "run-logs-sse", "run-logs-text"])
async def test_an_open_stream_holds_no_request_session(
    app: FastAPI,
    db: Session,
    db_engine: Engine,
    opened: list[Session],
    stream: str,
) -> None:
    url = {
        "session": lambda: _session_stream_url(db),
        "run-logs-sse": lambda: _run_logs_url(db, None),
        "run-logs-text": lambda: _run_logs_url(db, "text"),
    }[stream]()
    postgres = db_engine.dialect.name == "postgresql"
    checked_out = db_engine.pool.checkedout() if postgres else None

    async with (
        httpx.AsyncClient(
            transport=StreamingASGITransport(app), base_url="http://t"
        ) as client,
        client.stream("GET", url) as response,
    ):
        assert response.status_code == 200
        assert opened
        assert [s.in_transaction() for s in opened] == [False] * len(opened)
        if postgres:
            assert db_engine.pool.checkedout() == checked_out
