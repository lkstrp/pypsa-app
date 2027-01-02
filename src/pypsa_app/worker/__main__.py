"""The server-mode worker service: ``python -m pypsa_app.worker``.

Needs the database (``PYPSA_APP_INFRA_DATABASE_URL``) and nothing from the api.
Registers as an instance serving the kinds with a cap above 0, heartbeats on its
own task, and runs the worker loop until SIGTERM or SIGINT asks it to stop.
"""

import asyncio
import contextlib
import logging
import signal
import sys

from pypsa_app.backend.database import get_engine, new_session
from pypsa_app.backend.extras import (
    MissingServerPackageError,
    require_server_packages,
)
from pypsa_app.backend.infrastructure import check_server_infrastructure
from pypsa_app.backend.jobs import liveness, nudge
from pypsa_app.backend.jobs.nudge import build_job_nudge
from pypsa_app.backend.migrations import verify_schema
from pypsa_app.backend.observability.bootstrap import bootstrap
from pypsa_app.backend.observability.logging import configure_logging
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.assistant.session_log import build_session_log
from pypsa_app.backend.services.projects.publish import materialise_all
from pypsa_app.backend.services.runs.backend_sync import load_configured_backends
from pypsa_app.backend.settings import env_var, field_source, settings
from pypsa_app.worker.host import build_worker
from pypsa_app.worker.jobs import Runtime
from pypsa_app.worker.site_sweep import mark_hub_dirs
from runner import RuntimeUnavailableError, TransportError
from runner.calls import CallSurface
from runner.exechost.client import ExecHostClient

logger = logging.getLogger(__name__)


def _sync_backends() -> None:
    if settings.runs_enabled:
        with new_session() as db:
            load_configured_backends(db)


async def _exec_surface() -> tuple[ExecHostClient | None, CallSurface | None]:
    """Return the exec-host client and its call surface.

    Both `None` when exec is off.
    """
    if not settings.exec_active:
        return None, None
    if settings.runs.exec_host_url is None or settings.runs.exec_host_secret is None:
        msg = (
            f"{env_var('runs.exec_runtime')} is active but "
            f"{env_var('runs.exec_host_url')} or "
            f"{env_var('runs.exec_host_secret')} is unset"
        )
        raise RuntimeError(msg)
    client = ExecHostClient(
        settings.runs.exec_host_url,
        settings.runs.exec_host_secret,
        expected_runtime=settings.resolved_exec_runtime,
    )
    try:
        await client.start()
    except TransportError:
        logger.warning("exec host not reachable yet", exc_info=True)
    except RuntimeUnavailableError as exc:
        logger.warning("exec host runtime mismatch: %s", exc)
    return client, CallSurface(executor=client, envs=client)


async def serve() -> None:
    """Register, run the worker loop to a stop, then deregister."""
    log = build_session_log(settings)
    job_nudge = build_job_nudge(settings.infra)
    nudge.install(job_nudge)
    mark_hub_dirs()
    client, surface = await _exec_surface()
    await asyncio.to_thread(_sync_backends)
    await asyncio.to_thread(materialise_all)
    worker = build_worker(Runtime(log, surface), nudge=job_nudge)
    liveness.register(sorted(worker.capped))
    heartbeat = asyncio.create_task(liveness.run_heartbeat_loop())
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, worker.request_stop)
    logger.info(
        "Worker serving %s, caps %s",
        ",".join(sorted(worker.capped)),
        settings.worker_caps,
    )
    watch = asyncio.create_task(runtime_settings.watch(job_nudge))
    try:
        await worker.run()
    finally:
        watch.cancel()
        await asyncio.gather(watch, return_exceptions=True)
        heartbeat.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await heartbeat
        try:
            liveness.deregister()
        except Exception:
            logger.warning(
                "Instance deregister failed",
                exc_info=True,
                extra={"instance_id": str(liveness.current_instance_id())},
            )
        if client is not None:
            await client.stop()
        await job_nudge.aclose()
        await log.aclose()
        get_engine().dispose()
        logger.info("Worker stopped")


def main() -> int:
    # Before `bootstrap`, which needs sentry-sdk when a DSN is set.
    configure_logging(settings.resolved_log_format)
    try:
        require_server_packages(settings)
    except MissingServerPackageError as exc:
        logger.error("%s", exc)  # noqa: TRY400 the message says it all, no traceback
        return 2
    bootstrap(settings)
    if field_source("infra.database_url") != "env":
        logger.error(
            "PYPSA_APP_INFRA_DATABASE_URL is required, the worker has no api to ask"
        )
        return 2
    # The api migrates; a worker that boots first or against another build stops here.
    verify_schema(get_engine())
    # Stored restart fields must be in before the checks.
    with new_session() as db:
        runtime_settings.reload(db, at_boot=True)
    check_server_infrastructure(settings)
    asyncio.run(serve())
    return 0


if __name__ == "__main__":
    sys.exit(main())
