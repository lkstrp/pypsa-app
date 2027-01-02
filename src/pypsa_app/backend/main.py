"""The ASGI application factory.

`create_app` builds a fresh app per call, so tests construct the real wiring.
"""

import logging
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.responses import Response

from pypsa_app.backend import boot, local_instance, spa
from pypsa_app.backend.__version__ import __description__, __version__
from pypsa_app.backend.api.body_limit import BodyLimitMiddleware
from pypsa_app.backend.api.cross_site import CrossSiteMiddleware
from pypsa_app.backend.api.error_handlers import install_exception_handlers
from pypsa_app.backend.api.framing import FramingMiddleware
from pypsa_app.backend.api.local_host import LocalHostMiddleware
from pypsa_app.backend.api.local_token import (
    LocalTokenMiddleware,
    redact_access_log,
)
from pypsa_app.backend.api.no_store import NoStoreMiddleware
from pypsa_app.backend.api.nul_text import refuse_nul_text
from pypsa_app.backend.api.openapi_merge import fold_mode_pairs
from pypsa_app.backend.api.ratelimit import (
    build_rate_limiter,
    rate_limit_default,
    rate_limit_store,
)
from pypsa_app.backend.api.routes import (
    admin,
    agent,
    auth,
    boards,
    charts,
    feedback,
    me,
    models,
    project_charts,
    project_documents,
    project_files,
    project_maps,
    project_members,
    project_networks,
    projects,
    runs,
    store,
    tables,
    version,
)
from pypsa_app.backend.api.routes import settings as settings_routes
from pypsa_app.backend.database import new_session
from pypsa_app.backend.filehost.listener import configured_origin
from pypsa_app.backend.infrastructure import check_redis_password
from pypsa_app.backend.observability.bootstrap import bootstrap
from pypsa_app.backend.observability.correlation import RequestIdMiddleware
from pypsa_app.backend.observability.health import SharedHealth, check_health
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.assistant.session_log import build_session_log
from pypsa_app.backend.settings import (
    API_V1_PREFIX,
    Settings,
    current,
    install,
)

logger = logging.getLogger(__name__)


def _add_middleware(app: FastAPI, settings: Settings, token: str | None) -> None:
    """Middleware, outermost last, since Starlette runs the last one added first."""
    # Innermost, so the refusals below come first and its own carry their headers.
    app.add_middleware(BodyLimitMiddleware, settings=settings)
    # Inside the host check, CORS preflights and response headers, so those go first.
    if token is not None:
        redact_access_log()
        app.add_middleware(
            LocalTokenMiddleware,
            token=token,
            data_dir=settings.data_dir_path,
            # The CLI's default, for a factory run that named no port.
            port=settings.app.port or 8000,
        )
    # Outside the token check, so a foreign write is a 403, not a 401.
    app.add_middleware(CrossSiteMiddleware, trusted=settings.trusted_origins)
    origins = settings.cors_origin_list
    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )
    app.add_middleware(NoStoreMiddleware)
    if settings.allowed_hosts is not None:
        app.add_middleware(LocalHostMiddleware, allowed=settings.allowed_hosts)
    # Outside CORS and the host check, so preflights and refusals carry them too.
    app.add_middleware(FramingMiddleware)
    # Outermost, so every response carries a request id, even one CORS refuses.
    app.add_middleware(RequestIdMiddleware)


def _include_routers(app: FastAPI, settings: Settings) -> None:
    """Mount the routers this deployment offers.

    Everything hangs off one parent router carrying the default rate limit,
    except the store, whose parent carries its own.
    """
    api = APIRouter(
        dependencies=[Depends(refuse_nul_text), Depends(rate_limit_default)]
    )
    if settings.auth_enabled:
        api.include_router(auth.router, prefix=f"{API_V1_PREFIX}/auth", tags=["auth"])
        # Local mode has no admin surface, the synthetic system user is the
        # only account and it is already an admin.
        api.include_router(
            admin.router, prefix=f"{API_V1_PREFIX}/admin", tags=["admin"]
        )
    if settings.feedback_enabled:
        api.include_router(feedback.router, prefix=API_V1_PREFIX, tags=["feedback"])
    # Before the main projects router, whose /{project_id} would otherwise claim
    # /browse and answer a bad-UUID error.
    if settings.local_files_enabled:
        api.include_router(
            projects.local_router, prefix=f"{API_V1_PREFIX}/projects", tags=["projects"]
        )
    api.include_router(
        boards.router, prefix=f"{API_V1_PREFIX}/projects", tags=["boards"]
    )
    api.include_router(
        projects.router, prefix=f"{API_V1_PREFIX}/projects", tags=["projects"]
    )
    api.include_router(
        project_charts.router, prefix=f"{API_V1_PREFIX}/projects", tags=["charts"]
    )
    api.include_router(
        project_documents.router,
        prefix=f"{API_V1_PREFIX}/projects",
        tags=["documents"],
    )
    api.include_router(
        project_maps.router, prefix=f"{API_V1_PREFIX}/projects", tags=["maps"]
    )
    api.include_router(
        project_networks.router,
        prefix=f"{API_V1_PREFIX}/projects",
        tags=["projects"],
    )
    api.include_router(
        project_files.router,
        prefix=f"{API_V1_PREFIX}/projects",
        tags=["projects"],
    )
    api.include_router(
        project_members.router,
        prefix=f"{API_V1_PREFIX}/projects",
        tags=["projects"],
    )
    api.include_router(charts.router, prefix=API_V1_PREFIX, tags=["charts"])
    api.include_router(tables.router, prefix=API_V1_PREFIX, tags=["tables"])
    api.include_router(models.router, prefix=f"{API_V1_PREFIX}/models", tags=["models"])
    api.include_router(me.router, prefix=f"{API_V1_PREFIX}/me", tags=["me"])
    api.include_router(
        version.router, prefix=f"{API_V1_PREFIX}/version", tags=["version"]
    )
    # Instance-wide, admin-gated (SYSTEM_MANAGE). Local mode reaches it through
    # its synthetic admin, so it always mounts rather than gating on mode.
    api.include_router(
        settings_routes.router,
        prefix=f"{API_V1_PREFIX}/settings",
        tags=["settings"],
    )
    # Mounted with runs off too, so that a launch can say why it is refused.
    api.include_router(runs.router, prefix=f"{API_V1_PREFIX}/runs", tags=["runs"])
    # Each turn gates on the per-request capability.
    api.include_router(agent.router, prefix=f"{API_V1_PREFIX}/agent", tags=["agent"])
    app.include_router(api)
    if settings.store_bucket_enabled:
        store_api = APIRouter(
            dependencies=[Depends(refuse_nul_text), Depends(rate_limit_store)]
        )
        store_api.include_router(
            store.router, prefix=f"{API_V1_PREFIX}/store", tags=["store"]
        )
        app.include_router(store_api)


def _add_service_routes(app: FastAPI, settings: Settings) -> None:
    """Health, which belongs to the app rather than a domain."""
    shared_health = SharedHealth()

    @app.get("/health")
    async def health_check(request: Request) -> Response:
        report = await shared_health.report(
            lambda: check_health(
                request.app.state.health_probes,
                version=__version__,
                mode=settings.mode,
            )
        )
        status_code = 503 if report["status"] == "unhealthy" else 200
        return JSONResponse(report, status_code=status_code)


def _install_stored_overrides() -> None:
    """Layer the stored overrides over the environment.

    A database that cannot be reached yet leaves the environment-only settings, the
    lifespan's own database step reports it.
    """
    try:
        with new_session() as db:
            runtime_settings.reload(db, at_boot=True)
    except (SQLAlchemyError, OSError):
        logger.warning(
            "Stored settings not read at boot, using the environment only",
            exc_info=True,
        )


def create_app(
    settings: Settings | None = None,
    *,
    worker_factory: Callable[..., object] | None = None,
    serve_file_host: bool = True,
    require_local_token: bool = True,
) -> FastAPI:
    """Assemble the application, installing the given settings if any.

    ``worker_factory`` builds the local in-process worker, `Worker` when None.
    ``serve_file_host`` False skips the file-host listener, so tests bind no port.
    ``require_local_token`` False leaves a local app's API open, for tests and the
    spec dump.
    """
    if settings is not None:
        install(settings)
    else:
        # Before CORS and the rate limiter read their fields.
        current()
        _install_stored_overrides()
    settings = current()
    bootstrap(settings)
    if settings.infra.redis_url:
        # The clients built below quote a URL they cannot parse.
        check_redis_password(settings.infra.redis_url)
    token = None
    if require_local_token and settings.is_local:
        token = local_instance.read_token(settings.data_dir_path)
        if token is None:
            msg = "No local token in the data folder. Start the app with `pypsa-app`."
            raise RuntimeError(msg)

    app = FastAPI(
        title="PyPSA App",
        version=__version__,
        description=__description__,
        openapi_url=f"{API_V1_PREFIX}/openapi.json",
        docs_url="/docs" if settings.api_docs_enabled else None,
        redoc_url="/redoc" if settings.api_docs_enabled else None,
        lifespan=boot.make_lifespan(),
    )

    app.state.rate_limiter = (
        build_rate_limiter(settings.infra) if settings.ratelimit_active else None
    )
    app.state.session_log = build_session_log(settings)
    # The lifespan builds and starts the worker, local mode only.
    app.state.worker_factory = worker_factory
    app.state.worker = None
    app.state.worker_task = None
    app.state.job_nudge = None
    # The lifespan replaces the origin with the bound one when it serves.
    app.state.serve_file_host = serve_file_host
    app.state.file_host_origin = configured_origin(settings)
    boot.install_health_probes(app)
    _fold_openapi_pairs(app)

    _add_middleware(app, settings, token)
    install_exception_handlers(app)
    _include_routers(app, settings)
    _add_service_routes(app, settings)
    # Last: its catch-all route would otherwise swallow everything after it.
    spa.add_spa_routes(app)
    return app


def _fold_openapi_pairs(app: FastAPI) -> None:
    """Serve the spec with `-Input`/`-Output` pairs of one shape folded."""
    build = app.openapi

    def openapi() -> dict[str, Any]:
        if app.openapi_schema is None:
            app.openapi_schema = fold_mode_pairs(build())
        return app.openapi_schema

    app.openapi = openapi
