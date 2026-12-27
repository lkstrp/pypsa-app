"""The composition root: builds the stores, mounts the routers, runs the workers."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from console.api.app import build_router
from console.api.case_routes import router as case_router
from console.api.connections import router as connections_router
from console.api.graph_routes import router as graph_router
from console.api.inbox_routes import router as inbox_router
from console.api.live import SpanBroker
from console.api.overview_routes import router as overview_router
from console.api.results_cache import ResultsCache
from console.api.results_routes import router as results_router
from console.api.review_routes import router as review_router
from console.api.runner import BatchRunner, Starter, SubprocessStarter
from console.api.schedule_routes import router as schedule_router
from console.api.sweep import sweep_forever
from console.client import AppClient
from console.ingest.definitions import DefinitionFetcher
from console.ingest.feedback_routes import RateLimiter, with_feedback_schemas
from console.ingest.feedback_routes import router as feedback_router
from console.ingest.receiver import router as receiver_router
from console.store.batches import BatchStore
from console.store.db import open_db
from console.store.feedback import FeedbackStore
from console.store.graphs import GraphStore
from console.store.schedules import ScheduleStore
from console.store.sessions import SessionStore
from console.store.spans import SpanStore

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from starlette.responses import Response as StarletteResponse
    from starlette.types import Scope

    from console.config import ConsoleConfig
    from console.evals.sim import SimUser
    from console.store.db import Database

logger = logging.getLogger(__name__)

_NOT_FOUND = 404
_STATIC_DIR = Path(__file__).parent / "static"


def _seed_owned_state(
    app: FastAPI,
    store: SpanStore | None,
    client: AppClient | None,
    sim: SimUser | None,
    batches: BatchStore | None,
    schedules: ScheduleStore | None = None,
    feedback: FeedbackStore | None = None,
) -> None:
    """Land caller-owned `store`/`client`/`sim` on `app.state` up front.

    `httpx.ASGITransport` - what tests use - never runs the lifespan, so
    anything the caller passed in must be visible before the first request,
    not just from the lifespan's own assignment of what it owns.
    """
    if store is not None:
        app.state.store = store
    if batches is not None:
        app.state.batches = batches
    if client is not None:
        app.state.client = client
    if schedules is not None:
        app.state.schedules = schedules
    if feedback is not None:
        app.state.feedback = feedback
    app.state.sim = sim


def _make_runner(
    app: FastAPI, config: ConsoleConfig, starter: Starter | None
) -> BatchRunner:
    return BatchRunner(
        app.state.batches,
        app.state.schedules,
        app.state.client,
        config,
        starter or SubprocessStarter(),
    )


def _make_fetcher(app: FastAPI) -> DefinitionFetcher:
    # Read the client per fetch, since it lands on `app.state` in the lifespan.
    return DefinitionFetcher(app.state.graphs, lambda: app.state.client)


def create_app(  # noqa: PLR0913, PLR0915 - one route per resource
    config: ConsoleConfig,
    *,
    store: SpanStore | None = None,
    client: AppClient | None = None,
    sim: SimUser | None = None,
    batches: BatchStore | None = None,
    schedules: ScheduleStore | None = None,
    feedback: FeedbackStore | None = None,
    sessions: SessionStore | None = None,
    starter: Starter | None = None,
    graphs: GraphStore | None = None,
    db: Database | None = None,
) -> FastAPI:
    """Build the console app.

    `store`/`client`/`batches` passed in are owned by the caller: they land on
    `app.state` immediately (before the lifespan ever runs, since
    `httpx.ASGITransport` - what tests use - never runs it), and the lifespan
    only opens and closes the ones not given. `sim` always wins over a
    config-backed one, which the first sim-reply builds lazily instead
    (`_get_sim`).
    """
    owns_store = store is None
    owns_client = client is None
    owns_batches = batches is None
    owns_schedules = schedules is None
    owns_feedback = feedback is None
    owns_sessions = sessions is None
    owns_graphs = graphs is None
    needs_db = (
        owns_store
        or owns_batches
        or owns_schedules
        or owns_feedback
        or owns_sessions
        or owns_graphs
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:  # noqa: PLR0912
        shared = db
        opened: Database | None = None
        if shared is None and needs_db:
            shared = opened = open_db(config.db_path)
        if shared is not None:
            if owns_store:
                app.state.store = SpanStore(shared)
            if owns_batches:
                app.state.batches = BatchStore(shared)
            if owns_schedules:
                app.state.schedules = ScheduleStore(shared)
            if owns_feedback:
                app.state.feedback = FeedbackStore(shared, config.data_dir / "feedback")
            if owns_sessions:
                app.state.sessions = SessionStore(shared)
            if owns_graphs:
                app.state.graphs = GraphStore(shared)
                app.state.fetcher = _make_fetcher(app)
        # A deploy may change how records derive, so each start recomputes them.
        app.state.sessions.mark_all_stale()
        if owns_client:
            app.state.client = AppClient(config)
        if not hasattr(app.state, "runner"):
            app.state.runner = _make_runner(app, config, starter)
        runner: BatchRunner = app.state.runner
        runner.recover()
        sweep = asyncio.create_task(
            sweep_forever(
                app.state.store,
                app.state.batches,
                app.state.schedules,
                app.state.client,
                config,
                app.state.sessions,
            )
        )
        worker = asyncio.create_task(runner.work_forever())
        ticker = asyncio.create_task(runner.tick_forever())
        try:
            yield
        finally:
            runner.shutdown()
            await app.state.fetcher.aclose()
            for task in (sweep, worker, ticker):
                task.cancel()
            for task in (sweep, worker, ticker):
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            if owns_client:
                await app.state.client.__aexit__(None, None, None)
            if opened is not None:
                opened.close()

    app = FastAPI(lifespan=lifespan)
    app.state.config = config
    app.state.broker = SpanBroker()
    app.state.feedback_limiter = RateLimiter()
    _seed_owned_state(app, store, client, sim, batches, schedules, feedback)
    if sessions is not None:
        app.state.sessions = sessions
    if graphs is not None:
        app.state.graphs = graphs
        app.state.fetcher = _make_fetcher(app)
    if batches is not None and schedules is not None and client is not None:
        app.state.runner = _make_runner(app, config, starter)
    app.state.results = ResultsCache()
    app.include_router(schedule_router)
    app.include_router(connections_router)
    app.include_router(graph_router)
    app.include_router(results_router)
    app.include_router(case_router)
    app.include_router(overview_router)
    app.include_router(review_router)
    app.include_router(feedback_router)
    app.include_router(inbox_router)
    app.include_router(receiver_router)
    app.include_router(build_router(config))

    def _openapi() -> dict[str, Any]:
        if app.openapi_schema is None:
            app.openapi_schema = with_feedback_schemas(FastAPI.openapi(app))
        return app.openapi_schema

    app.openapi = _openapi

    @app.get("/healthz", include_in_schema=False)
    async def healthz(request: Request) -> Response:
        try:
            await asyncio.to_thread(request.app.state.store.ping)
        except sqlite3.Error:
            logger.exception("health check: store unavailable")
            return JSONResponse({"status": "unavailable"}, status_code=503)
        return JSONResponse({"status": "ok"})

    if (_STATIC_DIR / "index.html").exists():
        app.mount("/", _SpaStaticFiles(directory=_STATIC_DIR, html=True), name="static")

    return app


class _SpaStaticFiles(StaticFiles):
    """Static files that serve index.html for unknown non-API paths.

    The console is a client-routed SPA, so a deep link like /sessions/{id}
    must load index.html; API paths keep their real 404.
    """

    async def get_response(self, path: str, scope: Scope) -> StarletteResponse:
        request_path = str(scope.get("path", ""))
        try:
            response = await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            if exc.status_code != _NOT_FOUND or request_path.startswith(
                ("/api/", "/v1/")
            ):
                raise
            return await super().get_response("index.html", scope)
        if response.status_code == _NOT_FOUND and not request_path.startswith(
            ("/api/", "/v1/")
        ):
            return await super().get_response("index.html", scope)
        return response
