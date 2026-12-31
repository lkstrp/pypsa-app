"""The lifespan, what the process does between starting and stopping."""

import asyncio
import contextlib
import inspect
import logging
import signal
from collections.abc import AsyncGenerator, Callable, Coroutine, Sequence
from contextlib import (
    AbstractAsyncContextManager,
    AsyncExitStack,
    asynccontextmanager,
)
from functools import partial
from typing import TYPE_CHECKING

from fastapi import FastAPI
from sqlalchemy import text

from pypsa_app.backend import spa
from pypsa_app.backend.__version__ import __version__
from pypsa_app.backend.auth import session
from pypsa_app.backend.auth.authenticate import ensure_system_user
from pypsa_app.backend.cache import CacheProbe, get_cache_service
from pypsa_app.backend.database import DatabaseProbe, get_engine, new_session
from pypsa_app.backend.filehost.listener import start_file_host
from pypsa_app.backend.infrastructure import (
    check_server_infrastructure,
    warn_forwarded_allow_ips,
    warn_unsafe_process,
)
from pypsa_app.backend.jobs import liveness, nudge
from pypsa_app.backend.jobs.nudge import build_job_nudge
from pypsa_app.backend.migrations import prepare_database
from pypsa_app.backend.observability.health import (
    Check,
    Probe,
    SettingsProbe,
    SkippedProbe,
    healthy,
    unhealthy,
)
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.llm import (
    allowed_models,
    sync_on_boot,
    warn_uncatalogued_tiers,
)
from pypsa_app.backend.services.projects.template_publish import publish_templates
from pypsa_app.backend.services.runs.backend_sync import (
    OrphanedRuns,
    fail_orphaned_runs,
    load_configured_backends,
)
from pypsa_app.backend.services.runs.compute.local import (
    LocalExecutorProbe,
    build_local_exec,
)
from pypsa_app.backend.services.runs.control import stop_job
from pypsa_app.backend.services.runs.exec_host import (
    ExecHostHealthProbe,
    verify_exec_host_runtime,
)
from pypsa_app.backend.settings import (
    Capacity,
    dropped_overrides,
    env_var,
    settings,
)
from pypsa_app.redaction import redact_url
from pypsa_app.worker.site_sweep import mark_hub_dirs
from pypsa_app.worker.tick import ReconcileProbe

if TYPE_CHECKING:
    from pypsa_app.worker.loop import Worker

logger = logging.getLogger(__name__)


def _prepare_database() -> None:
    """Migrate, verify the connection, and seed the implicit user if there is one."""
    prepare_database()

    db = new_session()
    try:
        db.execute(text("SELECT 1"))
        logger.info("Database ready")
        if not settings.auth_enabled:
            ensure_system_user(db)
    finally:
        db.close()


def _on_stop(stops: AsyncExitStack, part: str, stop: Callable[[], object]) -> None:
    """Register `stop`, sync or async, to run when the lifespan unwinds `stops`.

    A failing stop is logged, so the other stops run and a boot error stays the one
    raised.
    """

    async def run() -> None:
        try:
            result = stop()
            if inspect.isawaitable(result):
                await result
        except Exception:
            logger.warning("Stopping the %s failed", part, exc_info=True)
        else:
            logger.debug("Stopped %s", part)

    stops.push_async_callback(run)


def _start_auth(stops: AsyncExitStack) -> None:
    """Open the session store when auth is enabled."""
    if not settings.auth_enabled:
        logger.info("Authentication disabled")
        return

    cache = get_cache_service()
    _on_stop(stops, "cache", cache.close)
    if not cache.ping():
        msg = (
            "Session based auth requires Redis. "
            f"Set {env_var('infra.redis_url')} and ensure Redis is running."
        )
        raise RuntimeError(msg)

    # Connect now so a bad Redis configuration fails at startup.
    _on_stop(stops, "session store", session.get_session_store().close)


async def _sync_backends() -> None:
    """Sync configured backends into the DB and fail runs left on a retired `local`."""
    if settings.is_local:
        logger.info("Local runs enabled, executing from the jobs table")
    elif settings.local_backend_enabled:
        logger.info("Server-mode runs enabled, executing on the exec host")

    db = new_session()
    orphaned = OrphanedRuns(stop_ids=[])
    try:
        any_active = any(row.is_active for row in load_configured_backends(db))
        try:
            orphaned = fail_orphaned_runs(db)
        except Exception:
            db.rollback()
            logger.warning(
                "Failing runs left on the local backend failed", exc_info=True
            )
    finally:
        db.close()
    sends: list[Coroutine[object, object, None]] = []
    if orphaned.stop_ids and not settings.exec_active:
        logger.warning(
            "No exec host to stop %d failed local run(s) on, "
            "PYPSA_APP_RUNS_EXEC_RUNTIME=disabled",
            len(orphaned.stop_ids),
        )
    elif orphaned.stop_ids:
        sends += [stop_job(run_id, retired=True) for run_id in orphaned.stop_ids]
    await asyncio.gather(*sends)
    if not any_active:
        logger.info("No compute backends configured")


async def _sync_agent_models() -> None:
    """Seed the model catalogue from an env-set connection, off the turn hot path."""

    def sync() -> None:
        with new_session() as db:
            sync_on_boot(db)

    try:
        await asyncio.to_thread(sync)
    except Exception:
        logger.warning("Could not sync the model catalogue", exc_info=True)


def _build_node_runners(build: Callable[[], object] | None = None) -> None:
    """Build every node agent, so a broken graph aborts boot.

    `build` replaces the chat graph's cached build, for tests on another graph.
    """
    # The registry fills when the primary module loads, which the runner imports.
    from pypsa_app.backend.agent.runner import runners  # noqa: PLC0415

    (build or runners)()


async def _check_model_tiers() -> None:
    """Warn about each tier mapped to a model outside the catalogue.

    Never refuses boot: a failing endpoint leaves a correctly mapped model out of
    the catalogue too.
    """

    def read() -> list[str]:
        with new_session() as db:
            return allowed_models(db)

    warn_uncatalogued_tiers(settings.agent.model_tiers, await asyncio.to_thread(read))


def _verify_workflow_profiles() -> None:
    """Refuse boot when a manifest's specs name a key the app does not know."""
    from pypsa_app.backend.services.study.specs import (  # noqa: PLC0415
        check_profile_keys,
    )
    from pypsa_app.backend.workflows.profile import profiles  # noqa: PLC0415

    check_profile_keys(profiles())


def _start_liveness(kinds: Sequence[Capacity]) -> asyncio.Task[None]:
    """Register this process as an instance serving ``kinds``, and start its heartbeat.

    An api serves none, local mode passes its in-process worker's kinds.
    """
    liveness.register(kinds)
    return asyncio.create_task(liveness.run_heartbeat_loop())


async def _stop_liveness(task: asyncio.Task[None]) -> None:
    """Stop the heartbeat, then drop the instance row so its rows get reaped."""
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    try:
        liveness.deregister()
    except Exception:
        logger.warning(
            "Instance deregister failed, the reaper will settle it",
            exc_info=True,
            extra={"instance_id": str(liveness.current_instance_id())},
        )


async def _stop_settings_watch(task: asyncio.Task[None]) -> None:
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def _stop_api_after_file_host_exit() -> None:
    """Shut the api down as a failed startup does, so the supervisor restarts both."""
    logger.error("File host is gone, shutting down so the supervisor restarts the api")
    signal.raise_signal(signal.SIGTERM)


class WorkerProbe:
    """Whether the worker is up: the loop task locally, `Instance` rows on a server."""

    name = "worker"

    def __init__(
        self,
        *,
        local_task: Callable[[], asyncio.Task[None] | None],
        kinds: Sequence[Capacity],
    ) -> None:
        self._local_task = local_task
        self._kinds = kinds

    @staticmethod
    def _missing_kind(kinds: Sequence[Capacity]) -> Capacity | None:
        with new_session() as db:
            return next(
                (k for k in kinds if not liveness.live_worker_exists(db, k)), None
            )

    async def check(self) -> Check:
        if settings.is_local:
            task = self._local_task()
            if task is None:
                return unhealthy("worker loop not started")
            if task.done():
                if not task.cancelled() and task.exception() is not None:
                    return unhealthy("worker loop crashed")
                return unhealthy("worker loop stopped")
            return healthy("in-process")
        missing = await asyncio.to_thread(self._missing_kind, self._kinds)
        if missing is not None:
            return unhealthy(f"no live worker serves {missing}")
        return healthy(",".join(self._kinds))


def _log_worker_exit(task: asyncio.Task[None]) -> None:
    """Log a worker loop that died of an exception, so a crash is not silent."""
    if not task.cancelled() and (exc := task.exception()) is not None:
        logger.error("Worker loop crashed", exc_info=exc)


def build_worker(app: FastAPI) -> "Worker | None":
    """Return the in-process worker local mode runs, None on a server.

    Imported here, so a server-mode api never loads the agent or the worker loop.
    """
    if not settings.is_local:
        return None
    from pypsa_app.worker.host import build_worker as host_build_worker  # noqa: PLC0415
    from pypsa_app.worker.jobs import Runtime  # noqa: PLC0415

    # Built per lifespan so a second one never shares this one's lock set.
    app.state.local_exec = build_local_exec(settings)
    return host_build_worker(
        Runtime(app.state.session_log, app.state.local_exec.surface()),
        nudge=app.state.job_nudge,
        factory=app.state.worker_factory,
    )


def install_health_probes(app: FastAPI) -> None:
    """Pick the `/health` probes for this deployment shape, in report order.

    A dependency the shape does not use is a `SkippedProbe`, so the report keeps every
    key.
    """
    available: dict[Capacity, bool] = {
        "run": settings.runs_enabled,
        "task": True,
        "turn": True,
        "io": True,
    }
    caps = settings.worker_caps
    kinds: tuple[Capacity, ...] = tuple(
        kind
        for kind, usable in available.items()
        if usable and kind in settings.worker_kind_set and caps[kind] > 0
    )
    exec_host: Probe = (
        ExecHostHealthProbe()
        if settings.exec_active and not settings.is_local
        else SkippedProbe("exec_host")
    )
    local_executor: Probe = (
        LocalExecutorProbe(lambda: app.state.local_exec)
        if settings.is_local
        else SkippedProbe("local_executor")
    )
    reconcile: Probe = (
        ReconcileProbe(
            lambda: app.state.worker.tick_health if app.state.worker else None
        )
        if settings.is_local
        else SkippedProbe("reconcile")
    )
    app.state.health_probes = [
        DatabaseProbe(),
        CacheProbe(),
        WorkerProbe(local_task=lambda: app.state.worker_task, kinds=kinds),
        exec_host,
        local_executor,
        reconcile,
        SettingsProbe(dropped_overrides),
    ]


async def _stop_worker(
    app: FastAPI, worker: "Worker", task: asyncio.Task[None]
) -> None:
    """Ask the in-process worker to stop and wait for its loop to finish."""
    worker.request_stop()
    await asyncio.gather(task, return_exceptions=True)
    app.state.worker_task = None


def _check_environment() -> None:
    """Warn about risky settings and refuse a server without its stack."""
    warn_unsafe_process(settings)
    check_server_infrastructure(settings)
    warn_forwarded_allow_ips(settings)


def make_lifespan() -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:
    """Build the lifespan for the installed settings."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        async with AsyncExitStack() as stops:
            # `create_app` built these, so they are registered first and close last,
            # the database after everything that writes to it.
            _on_stop(stops, "database", lambda: get_engine().dispose())
            _on_stop(stops, "session log", app.state.session_log.aclose)
            if app.state.rate_limiter is not None:
                _on_stop(stops, "rate limiter", app.state.rate_limiter.aclose)

            _check_environment()
            logger.info(
                "Starting PyPSA Web App API %s against %s",
                __version__,
                redact_url(settings.infra.database_url),
            )

            if not spa.SPA_INDEX.exists():
                logger.warning(
                    "No built frontend found, / will answer 503 until one exists. "
                    "Build it with: %s",
                    spa.BUILD_COMMAND,
                )

            _verify_workflow_profiles()
            _prepare_database()
            if settings.store_bucket_enabled:
                await asyncio.to_thread(publish_templates)
            mark_hub_dirs()
            _start_auth(stops)
            # Local mode hands this same nudge to its in-process worker.
            job_nudge = build_job_nudge(settings.infra)
            _on_stop(stops, "job nudge", job_nudge.aclose)
            nudge.install(job_nudge)
            app.state.job_nudge = job_nudge

            # A limiter that cannot count does not limit, so refuse to serve.
            if app.state.rate_limiter is not None and not (
                await app.state.rate_limiter.storage.check()
            ):
                msg = (
                    "Rate limit storage unreachable at "
                    f"{redact_url(settings.infra.redis_url or '')}"
                )
                raise RuntimeError(msg)

            # Built per entry, so a second lifespan never inherits a stopped worker.
            worker = build_worker(app)
            app.state.worker = worker
            heartbeat = _start_liveness(sorted(worker.capped) if worker else ())
            _on_stop(stops, "heartbeat", partial(_stop_liveness, heartbeat))
            watch = asyncio.create_task(runtime_settings.watch(job_nudge))
            _on_stop(stops, "settings watch", partial(_stop_settings_watch, watch))

            await _sync_backends()
            await _sync_agent_models()
            _build_node_runners()
            await _check_model_tiers()

            await verify_exec_host_runtime(settings)

            # Assistant monitors settle in the worker's tick, so it runs without runs.
            if worker is not None:
                worker_task = asyncio.create_task(worker.run())
                _on_stop(
                    stops, "worker", partial(_stop_worker, app, worker, worker_task)
                )
                worker_task.add_done_callback(_log_worker_exit)
                app.state.worker_task = worker_task
                logger.info(
                    "Worker started, tick every %ss (runs %s)",
                    settings.runs.sync_interval,
                    "enabled" if settings.runs_enabled else "disabled",
                )

            if app.state.serve_file_host:
                file_host = await start_file_host(
                    settings, on_unexpected_exit=_stop_api_after_file_host_exit
                )
                _on_stop(stops, "file host", file_host.stop)
                app.state.file_host_origin = file_host.origin

            yield

            logger.info("Shutting down PyPSA Web App API")

        logger.info("Shutdown complete")

    return lifespan
