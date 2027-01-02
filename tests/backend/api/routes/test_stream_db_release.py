"""Streaming routes release the request's database session before the stream opens.

Yield-dependency teardown runs only once the response ends, which for a stream is
the client's disconnect. A session still held there pins a pooled connection,
idle in transaction, for as long as the tab or the log tail stays open.
"""

from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest
from fastapi import APIRouter, FastAPI
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.api.routes.project_networks import router as networks_router
from pypsa_app.backend.api.routes.projects import router as projects_router
from pypsa_app.backend.api.routes.runs import router as runs_router
from pypsa_app.backend.api.routes.store import router as store_router
from pypsa_app.backend.bucket import holder as bucket_holder
from pypsa_app.backend.bucket.client import Bucket
from pypsa_app.backend.models import AgentSession, RunStatus, StorePointer, StoreTier
from pypsa_app.backend.services.runs import console
from tests.backend.api.routes.agent.helpers import AGENT_PREFIX
from tests.backend.api.routes.runs.helpers import add_run
from tests.support import s3
from tests.support.bucket import put_chunked
from tests.support.git import clone_seeded, git
from tests.support.networks import dispatch_network
from tests.support.record_copies import recorded_copy
from tests.support.streaming_asgi import StreamingASGITransport
from tests.support.users import add_project, admin_user
from tests.support.worlds import single_connection

# Above the 1 MiB a bucket read yields at a time.
PART_BYTES = 2 * 1024 * 1024


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return (
        (agent_router, AGENT_PREFIX),
        (runs_router, "/runs"),
        (store_router, "/store"),
        (networks_router, "/projects"),
        (projects_router, "/projects"),
    )


@pytest.fixture
def bucket(app: FastAPI) -> Iterator[Bucket]:
    with s3.store_bucket() as store:
        bucket_holder.install(store)
        yield store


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
    console.append(run.id, "line one\nline two\n")
    query = f"?format={output_format}" if output_format else ""
    return f"/runs/{run.id}/logs{query}"


def _object_url(db: Session, bucket: Bucket) -> str:
    """The URL of a published blob stored in two parts."""
    digest = put_chunked(bucket, [b"a" * PART_BYTES, b"b" * PART_BYTES])
    db.add(
        StorePointer(tier=StoreTier.PUBLIC, key="big", hash=digest, size=2 * PART_BYTES)
    )
    db.commit()
    return f"/store/objects/{digest}"


def _export_url() -> str:
    record = recorded_copy(dispatch_network)
    return f"{record.url('export')}?path={record.path}"


def _history_url(db: Session, tmp_path: Path) -> str:
    project = add_project(db, admin_user(db))
    workdir = clone_seeded(project, tmp_path, {"Snakefile": "rule all:\n"})
    project.workflow_sha = git("rev-parse", "HEAD", cwd=workdir)
    db.commit()
    return f"/projects/{project.id}/history/bundle"


@pytest.mark.parametrize(
    "stream",
    ["session", "run-logs-sse", "run-logs-text", "object", "export", "history-bundle"],
)
async def test_an_open_stream_holds_no_request_session(
    app: FastAPI,
    db: Session,
    db_engine: Engine,
    opened: list[Session],
    bucket: Bucket,
    tmp_path: Path,
    stream: str,
) -> None:
    urls: dict[str, Callable[[], str]] = {
        "session": lambda: _session_stream_url(db),
        "run-logs-sse": lambda: _run_logs_url(db, None),
        "run-logs-text": lambda: _run_logs_url(db, "text"),
        "object": lambda: _object_url(db, bucket),
        "export": _export_url,
        "history-bundle": lambda: _history_url(db, tmp_path),
    }
    url = urls[stream]()
    postgres = db_engine.dialect.name == "postgresql"
    checked_out = db_engine.pool.checkedout() if postgres else None

    async with (
        httpx.AsyncClient(
            transport=StreamingASGITransport(app, paced=True), base_url="http://t"
        ) as client,
        client.stream("GET", url) as response,
    ):
        assert response.status_code == 200
        assert opened
        assert [s.in_transaction() for s in opened] == [False] * len(opened)
        if postgres:
            assert db_engine.pool.checkedout() == checked_out


async def test_a_slow_download_leaves_the_only_connection_free(
    app: FastAPI, db: Session, db_engine: Engine, bucket: Bucket
) -> None:
    url = _object_url(db, bucket)
    project_url = f"/projects/{add_project(db, admin_user(db)).id}"
    db.commit()

    with single_connection(db_engine):
        async with (
            httpx.AsyncClient(
                transport=StreamingASGITransport(app, paced=True), base_url="http://t"
            ) as client,
            client.stream("GET", url) as download,
        ):
            assert download.status_code == 200
            body = download.aiter_raw()
            assert (await anext(body)).startswith(b"a")

            other = await client.get(project_url)

            assert other.status_code == 200, other.text
