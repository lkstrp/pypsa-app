"""Run the file-host app on its own port inside the api process."""

from __future__ import annotations

import asyncio
import contextlib
import errno
import logging
import socket
from dataclasses import dataclass
from typing import TYPE_CHECKING

import uvicorn

from pypsa_app.backend.filehost.app import create_file_host_app

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Generator

    from pypsa_app.backend.settings import Settings

logger = logging.getLogger(__name__)

_STARTUP_TIMEOUT = 10.0


@dataclass(frozen=True)
class FileHostHandle:
    origin: str
    stop: Callable[[], Awaitable[None]]


class _EmbeddedServer(uvicorn.Server):
    """A uvicorn server that leaves signals to the api's own server."""

    @contextlib.contextmanager
    def capture_signals(self) -> Generator[None]:
        yield


def _bind(host: str, port: int) -> socket.socket:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
    except OSError:
        sock.close()
        raise
    return sock


def _bind_with_fallback(settings: Settings) -> socket.socket:
    """Bind the file-host port.

    A taken port falls back to a free one in local mode, unless
    PYPSA_APP_STORE_FILE_HOST_URL is set: links would then name a port nobody
    listens on.
    """
    if settings.serves_publicly:
        if settings.store.file_host_port is None:
            msg = "file_host_port must be set in server mode"
            raise RuntimeError(msg)
        return _bind("0.0.0.0", settings.store.file_host_port)  # noqa: S104
    host = settings.app.bind_host or "127.0.0.1"
    try:
        return _bind(host, settings.store.file_host_port or 0)
    except OSError as exc:
        if exc.errno != errno.EADDRINUSE or settings.store.file_host_url:
            raise
    sock = _bind(host, 0)
    logger.warning(
        "File host port %s is taken, listening on %s instead",
        settings.store.file_host_port,
        sock.getsockname()[1],
    )
    return sock


def configured_origin(settings: Settings, port: int | None = None) -> str:
    """Return the public base links are minted against."""
    if settings.store.file_host_url:
        return settings.store.file_host_url.rstrip("/")
    return f"http://localhost:{port or settings.store.file_host_port}"


async def _wait_started(server: uvicorn.Server, task: asyncio.Task[None]) -> None:
    async with asyncio.timeout(_STARTUP_TIMEOUT):
        while not server.started:
            if task.done():
                task.result()
                msg = "file host exited during startup"
                raise OSError(msg)
            await asyncio.sleep(0.01)


async def start_file_host(
    settings: Settings, *, on_unexpected_exit: Callable[[], None]
) -> FileHostHandle:
    """Bind the port and serve the file host until `stop` is awaited.

    Raises `OSError` when a server-mode port is taken or the server fails to start.
    `on_unexpected_exit` runs when the server dies after startup, not on `stop`.
    """
    sock = _bind_with_fallback(settings)
    try:
        origin = configured_origin(settings, sock.getsockname()[1])
        app = create_file_host_app(
            base_url=origin,
            app_origins=settings.app_origins,
            keys=settings.file_host_keyring,
            code_hosts=settings.store.file_host_code_hosts,
            data_hosts=settings.store.file_host_data_hosts,
        )
    except BaseException:
        sock.close()
        raise
    server = _EmbeddedServer(
        uvicorn.Config(app, lifespan="off", log_config=None, access_log=False)
    )
    task = asyncio.create_task(server.serve(sockets=[sock]))

    serving = False

    def log_exit(done: asyncio.Task[None]) -> None:
        if done.cancelled():
            return
        if (exc := done.exception()) is not None:
            logger.error("File host crashed", exc_info=exc)
        elif not server.should_exit:
            logger.error("File host exited unexpectedly")
        else:
            return
        if serving:
            on_unexpected_exit()

    task.add_done_callback(log_exit)

    async def stop() -> None:
        server.should_exit = True
        try:
            await asyncio.wait_for(task, _STARTUP_TIMEOUT)
        except TimeoutError:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        except Exception:
            logger.debug("File host had already crashed", exc_info=True)
        finally:
            sock.close()

    try:
        await _wait_started(server, task)
    except BaseException:
        await stop()
        raise
    serving = True
    logger.info(
        "File host listening on %s, links point at %s", sock.getsockname(), origin
    )
    return FileHostHandle(origin=origin, stop=stop)
