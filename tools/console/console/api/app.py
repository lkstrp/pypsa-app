"""The console API routes: sessions, turns, spans, prompts, the app proxy and acting."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any
from uuid import UUID

import httpx
import yaml
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic_ai.exceptions import AgentRunError

from console.api.acting import (
    UnknownPersonaError,
    compose_stream,
    dialog_from_messages,
    persona_instructions,
    personas,
)
from console.api.live import live_stream_response, sse_response
from console.api.prompt import NoModelRequest, prompt_diff, prompt_document
from console.api.proxy import session_figures, session_runs
from console.api.schemas import (
    ArtifactsView,
    ComposeRequest,
    ModelsResponse,
    NewSessionRequest,
    Persona,
    PromptDiff,
    PromptDocument,
    SessionArtifact,
    SessionFigure,
    SessionRow,
    SessionRun,
    SimReplyRequest,
    SpanDetail,
    SpanNode,
    Turn,
)
from console.api.sessions import (
    get_session,
    list_sessions,
    models_text,
    parse_app_datetime,
)
from console.api.turns import build_tree, build_turns, span_detail
from console.client import AppClient, AppError, TokenTotals
from console.evals.outcome import StudySnapshot
from console.evals.results import cache_stats
from console.evals.sim import SimUser

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from console.config import ConsoleConfig
    from console.store.spans import SpanStore

logger = logging.getLogger(__name__)

_NOT_FOUND = 404
_CONFLICT = 409
_UNPROCESSABLE = 422
_NO_MODEL_REQUEST_DETAIL = "turn has no model request yet"
_REF_PART_COUNT = 2
_APP_UNREACHABLE_STATUS = 502
_APP_UNREACHABLE_DETAIL = "app unreachable"
_SNAPSHOT_STAGES = ("scoping", "pre-bundle", "post-oracle")
_SIM_NOT_CONFIGURED_DETAIL = "sim not configured: set CONSOLE_SIM_API_KEY"


async def _app_messages(
    client: AppClient, session_id: str
) -> list[dict[str, Any]] | None:
    """Return the app's messages for `session_id`, or `None` when it is unreachable.

    An unreachable or erroring app degrades the turn list to span-only rows
    rather than failing the request.
    """
    try:
        return await client.messages(UUID(session_id))
    except (httpx.HTTPError, AppError, ValueError):
        logger.warning(
            "could not list app messages, degrading to span-derived turns",
            exc_info=True,
        )
        return None


def _parse_ref(ref: str) -> tuple[str, str]:
    """Split a `<session_id>/<message_id>` ref, requiring both parts UUID-shaped."""
    parts = ref.split("/")
    if len(parts) != _REF_PART_COUNT:
        raise HTTPException(status_code=_UNPROCESSABLE, detail="malformed ref")
    session_id, message_id = parts
    try:
        UUID(session_id)
        UUID(message_id)
    except ValueError as exc:
        raise HTTPException(status_code=_UNPROCESSABLE, detail="malformed ref") from exc
    return session_id, message_id


def _get_prompt_document(
    store: SpanStore, session_id: str, message_id: str
) -> PromptDocument:
    """Return a turn's `PromptDocument`.

    404 when unknown, 409 with no model request yet.
    """
    spans = store.spans_for_message(session_id, message_id)
    if not spans:
        raise HTTPException(status_code=_NOT_FOUND, detail="unknown turn")
    try:
        return prompt_document(session_id, message_id, spans)
    except NoModelRequest as exc:
        raise HTTPException(
            status_code=_CONFLICT, detail=_NO_MODEL_REQUEST_DETAIL
        ) from exc


@asynccontextmanager
async def _proxy_errors() -> AsyncGenerator[None]:
    """Map a proxied app call's failure to the matching HTTPException.

    `AppError` becomes an `HTTPException` with the same status and detail;
    `httpx.HTTPError` (an unreachable app, a timeout) becomes a uniform 502.
    Every proxy route below runs its app call under this.
    """
    try:
        yield
    except AppError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=_APP_UNREACHABLE_STATUS, detail=_APP_UNREACHABLE_DETAIL
        ) from exc


def _get_prompt_diff(store: SpanStore, a: str, b: str) -> PromptDiff:
    """Return the `PromptDiff` of the refs `a` and `b`.

    Each is a `<session_id>/<message_id>` ref.
    """
    session_a, message_a = _parse_ref(a)
    session_b, message_b = _parse_ref(b)
    doc_a = _get_prompt_document(store, session_a, message_a)
    doc_b = _get_prompt_document(store, session_b, message_b)
    return prompt_diff(doc_a, doc_b)


async def _ledger_cost(client: AppClient, session_id: str) -> float | None:
    """Return the app's ledger cost of the session.

    None for a non-UUID id, a session the app does not know (404) or an app
    without a cost block. Any other failure is logged and leaves cost None.
    """
    try:
        parsed = UUID(session_id)
    except ValueError:
        return None
    try:
        cost = await client.session_cost(parsed)
    except AppError as exc:
        if exc.status != _NOT_FOUND:
            logger.warning("could not read the app's session cost", exc_info=True)
        return None
    except httpx.HTTPError:
        logger.warning("could not read the app's session cost", exc_info=True)
        return None
    return None if cost is None else cost.eur


def _new_session_row(app_row: dict[str, Any]) -> SessionRow:
    """Return the merged `SessionRow` for a session the console just had the app create.

    `known_to_app` is always True and every span-derived field is zero/None -
    nothing has traced through the receiver for a session that was only just
    created.
    """
    updated_at = parse_app_datetime(app_row.get("updated_at"))
    return SessionRow(
        id=str(app_row["id"]),
        name=app_row.get("name"),
        models=models_text(app_row),
        project_id=app_row.get("project_id"),
        created_at=parse_app_datetime(app_row.get("created_at")),
        updated_at=updated_at,
        known_to_app=True,
        turns=0,
        input_tokens=0,
        output_tokens=0,
        last_span_at=None,
        last_activity=updated_at,
        batch=None,
        interview=None,
        status=None,
    )


def _get_sim(request: Request, config: ConsoleConfig) -> SimUser:
    """Return the request's `SimUser`, building and caching one on first use.

    The injected sim (`create_app(sim=...)`) always wins; otherwise one is
    built lazily here and cached on `app.state`, and only once
    `config.sim_api_key` is set - the 409 detail names the env var so a
    console operator knows what to configure.
    """
    sim: SimUser | None = request.app.state.sim
    if sim is not None:
        return sim
    if config.sim_api_key is None:
        raise HTTPException(status_code=_CONFLICT, detail=_SIM_NOT_CONFIGURED_DETAIL)
    sim = SimUser(config)
    request.app.state.sim = sim
    return sim


async def _primed_turn(
    client: AppClient, session_id: UUID, content: str
) -> tuple[tuple[str, dict[str, Any]], AsyncGenerator[tuple[str, dict[str, Any]]]]:
    """Post `content` and take the turn relay's first frame, the `message` one.

    The post runs inside the relay, so an app failure raises before any SSE.
    """
    frames = compose_stream(client, session_id, content)
    async with _proxy_errors():
        first = await anext(frames)
    return first, frames


async def _relay(
    first: tuple[str, dict[str, Any]],
    frames: AsyncGenerator[tuple[str, dict[str, Any]]],
    *,
    lead: tuple[str, dict[str, Any]] | None = None,
) -> AsyncGenerator[tuple[str, dict[str, Any]]]:
    """`lead` if any, then `first`, then the rest of `frames`; closes `frames`."""
    try:
        if lead is not None:
            yield lead
        yield first
        async for frame in frames:
            yield frame
    finally:
        await frames.aclose()


def _add_acting_routes(router: APIRouter, config: ConsoleConfig) -> None:
    """Register the routes that act as the user.

    They cover personas, new sessions, compose and sim-reply.
    """

    @router.get("/api/personas")
    async def get_personas() -> list[Persona]:
        return personas()

    @router.post("/api/sessions", status_code=201)
    async def create_new_session(
        body: NewSessionRequest, request: Request
    ) -> SessionRow:
        client: AppClient = request.app.state.client
        async with _proxy_errors():
            app_row = await client.create_session(
                body.project_id,
                body.name,
                model_overrides=body.model_overrides,
                instructions=body.instructions,
            )
        return _new_session_row(app_row)

    @router.post("/api/sessions/{session_id}/compose")
    async def compose(
        session_id: UUID, body: ComposeRequest, request: Request
    ) -> Response:
        client: AppClient = request.app.state.client
        first, frames = await _primed_turn(client, session_id, body.content)
        return sse_response(_relay(first, frames))

    @router.post("/api/sessions/{session_id}/sim-reply")
    async def sim_reply(
        session_id: UUID, body: SimReplyRequest, request: Request
    ) -> Response:
        client: AppClient = request.app.state.client
        try:
            instructions = persona_instructions(body.persona)
        except UnknownPersonaError as exc:
            raise HTTPException(status_code=_NOT_FOUND, detail=str(exc)) from exc
        sim = _get_sim(request, config)

        async with _proxy_errors():
            rows = await client.messages(session_id)
        dialog = dialog_from_messages(rows)
        try:
            reply = await sim.reply(instructions, dialog)
        except AgentRunError as exc:
            detail = (
                f"sim reply failed calling {config.sim_model} at "
                f"{config.sim_base_url}: {exc}"
            )
            raise HTTPException(
                status_code=_APP_UNREACHABLE_STATUS, detail=detail
            ) from exc

        first, frames = await _primed_turn(client, session_id, reply.text)
        sim_frame = ("sim", {"text": reply.text, "tokens": reply.tokens.model_dump()})
        return sse_response(_relay(first, frames, lead=sim_frame))


def _add_proxy_routes(router: APIRouter) -> None:
    """Register the routes that proxy reads from the app.

    They cover session detail and its sub-resources, projects, models.
    """

    @router.get("/api/sessions/{session_id}")
    async def get_session_detail(session_id: str, request: Request) -> SessionRow:
        row = await get_session(
            request.app.state.store,
            request.app.state.client,
            request.app.state.batches,
            session_id,
        )
        if row is None:
            raise HTTPException(status_code=_NOT_FOUND, detail="unknown session")
        cost = await _ledger_cost(request.app.state.client, session_id)
        if cost is None:
            return row
        stats = cache_stats(TokenTotals(), row.turns, cost)
        return row.model_copy(
            update={"cost_eur": cost, "cost_per_turn": stats.cost_per_turn}
        )

    @router.get("/api/sessions/{session_id}/messages")
    async def get_session_messages(
        session_id: UUID, request: Request
    ) -> list[dict[str, Any]]:
        async with _proxy_errors():
            try:
                rows: list[dict[str, Any]] = await request.app.state.client.messages(
                    session_id
                )
            except AppError as exc:
                # Another user's session: the app has no messages for this
                # account, so they come only from spans.
                if exc.status == _NOT_FOUND:
                    return []
                raise
            return rows

    @router.get("/api/sessions/{session_id}/artifacts")
    async def get_session_artifacts(
        session_id: UUID, request: Request
    ) -> ArtifactsView:
        client: AppClient = request.app.state.client
        async with _proxy_errors():
            study = await client.study(session_id)
        content = {"specs.yaml": None, "bundle.yaml": None}
        if study is not None:
            content = {
                "specs.yaml": study.get("specs"),
                "bundle.yaml": study.get("bundle"),
            }
        return ArtifactsView(
            artifacts=[
                SessionArtifact(
                    name=name,
                    content=None
                    if value is None
                    else yaml.safe_dump(value, sort_keys=False),
                )
                for name, value in content.items()
            ],
            snapshots=[StudySnapshot.from_study(study, s) for s in _SNAPSHOT_STAGES],
        )

    @router.get("/api/sessions/{session_id}/runs")
    async def get_session_runs(session_id: UUID, request: Request) -> list[SessionRun]:
        client: AppClient = request.app.state.client
        async with _proxy_errors():
            messages = await client.messages(session_id)
        runs = session_runs(messages)
        for run in runs:
            try:
                detail = await client.run(run.run_id)
            except (AppError, httpx.HTTPError):
                logger.warning(
                    "could not fetch run detail, leaving status unset",
                    extra={"run_id": run.run_id},
                    exc_info=True,
                )
                continue
            run.status = str(detail["status"])
        return runs

    @router.get("/api/sessions/{session_id}/figures")
    async def get_session_figures(
        session_id: UUID, request: Request
    ) -> list[SessionFigure]:
        async with _proxy_errors():
            messages = await request.app.state.client.messages(session_id)
        return session_figures(messages)

    @router.get("/api/projects")
    async def get_projects(request: Request) -> list[dict[str, Any]]:
        async with _proxy_errors():
            rows: list[dict[str, Any]] = await request.app.state.client.list_projects()
            return rows

    @router.get("/api/models")
    async def get_models(request: Request) -> ModelsResponse:
        async with _proxy_errors():
            version = await request.app.state.client.version()
        return ModelsResponse(
            agent=str(version["agent"]),
            node_models=version["node_models"],
            agent_models=version["agent_models"],
        )


def build_router(config: ConsoleConfig) -> APIRouter:
    """Return the session and batch read routes, plus the app-proxy and acting ones."""
    router = APIRouter()

    @router.get("/api/sessions")
    async def get_sessions(
        request: Request, batch: str | None = None, status: str | None = None
    ) -> list[SessionRow]:
        return await list_sessions(
            request.app.state.store,
            request.app.state.client,
            request.app.state.batches,
            batch=batch,
            status=status,
        )

    @router.get("/api/sessions/{session_id}/turns")
    async def get_turns(session_id: str, request: Request) -> list[Turn]:
        store: SpanStore = request.app.state.store
        turn_spans = store.turn_spans(session_id)
        messages = await _app_messages(request.app.state.client, session_id)
        return build_turns(
            messages,
            turn_spans,
            lambda message_id: store.spans_for_message(session_id, message_id),
        )

    @router.get("/api/sessions/{session_id}/turns/{message_id}/spans")
    async def get_turn_spans(
        session_id: str, message_id: str, request: Request
    ) -> list[SpanNode]:
        store: SpanStore = request.app.state.store
        spans = store.spans_for_message(session_id, message_id)
        if not spans:
            raise HTTPException(status_code=_NOT_FOUND, detail="no spans for this turn")
        return build_tree(spans)

    @router.get("/api/sessions/{session_id}/live")
    async def get_live(session_id: str, request: Request) -> Response:
        return live_stream_response(request.app.state.broker, session_id)

    @router.get("/api/spans/{span_id}")
    async def get_span(span_id: str, request: Request) -> SpanDetail:
        store: SpanStore = request.app.state.store
        span = store.span(span_id)
        if span is None:
            raise HTTPException(status_code=_NOT_FOUND, detail="span not found")
        return span_detail(span)

    @router.get("/api/sessions/{session_id}/turns/{message_id}/prompt")
    async def get_turn_prompt(
        session_id: str, message_id: str, request: Request
    ) -> PromptDocument:
        return _get_prompt_document(request.app.state.store, session_id, message_id)

    @router.get("/api/prompt-diff")
    async def get_prompt_diff(a: str, b: str, request: Request) -> PromptDiff:
        return _get_prompt_diff(request.app.state.store, a, b)

    _add_proxy_routes(router)
    _add_acting_routes(router, config)
    return router
