"""The file-host listener: a real port inside the process, stopped on demand."""

from __future__ import annotations

import asyncio
import socket
from contextlib import closing

import httpx
import pytest

from pypsa_app.backend.filehost import listener
from pypsa_app.backend.filehost.listener import start_file_host
from tests.support.app import POSTGRES_URL, REDIS_URL
from tests.support.settings import settings_override


def _never() -> None:
    pytest.fail("the exit callback must not fire")


def free_port() -> int:
    with closing(socket.socket()) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def loopback() -> None:
    """Skip where the sandbox forbids connecting to a local listener."""
    with closing(socket.socket()) as probe:
        probe.bind(("127.0.0.1", 0))
        probe.listen()
        try:
            socket.create_connection(probe.getsockname(), timeout=1).close()
        except PermissionError:
            pytest.skip("loopback connections are not permitted here")


@pytest.fixture
def taken() -> socket.socket:
    """A socket holding a port, as another process would."""
    blocker = socket.socket()
    # Same address as the listener, which macOS lets a wildcard bind slip past.
    blocker.bind(("127.0.0.1", 0))
    blocker.listen()
    yield blocker
    blocker.close()


@pytest.mark.usefixtures("loopback")
async def test_listener_answers_with_security_headers() -> None:
    port = free_port()
    handle = await start_file_host(
        settings_override(mode="local", store={"file_host_port": port}),
        on_unexpected_exit=_never,
    )
    try:
        assert handle.origin == f"http://localhost:{port}"
        async with httpx.AsyncClient() as client:
            response = await client.get(f"http://127.0.0.1:{port}/nope")
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["referrer-policy"] == "no-referrer"
    finally:
        await handle.stop()
    with pytest.raises(ConnectionRefusedError):
        socket.create_connection(("127.0.0.1", port), timeout=1).close()


async def test_taken_port_in_local_mode_falls_back_to_a_free_one(
    taken: socket.socket,
) -> None:
    wanted = taken.getsockname()[1]
    handle = await start_file_host(
        settings_override(mode="local", store={"file_host_port": wanted}),
        on_unexpected_exit=_never,
    )
    try:
        picked = int(handle.origin.rsplit(":", 1)[1])
        assert picked != wanted
    finally:
        await handle.stop()


async def test_configured_url_does_not_fall_back_to_another_port(
    taken: socket.socket,
) -> None:
    with pytest.raises(OSError):  # noqa: PT011
        await start_file_host(
            settings_override(
                mode="local",
                store={
                    "file_host_port": taken.getsockname()[1],
                    "file_host_url": "http://files.localhost:9",
                },
            ),
            on_unexpected_exit=_never,
        )


async def test_taken_port_in_server_mode_raises() -> None:
    with closing(socket.socket()) as blocker:
        blocker.bind(("0.0.0.0", 0))
        blocker.listen()
        settings = settings_override(
            mode="server",
            infra={"database_url": POSTGRES_URL, "redis_url": REDIS_URL},
            store={"file_host_port": blocker.getsockname()[1]},
        )
        with pytest.raises(OSError):  # noqa: PT011
            await start_file_host(settings, on_unexpected_exit=_never)


def _running_server() -> listener._EmbeddedServer:
    """The embedded server whose serve loop is running, found through its task."""
    for task in asyncio.all_tasks():
        frame = getattr(task.get_coro(), "cr_frame", None)
        server = frame.f_locals.get("self") if frame else None
        if isinstance(server, listener._EmbeddedServer):
            return server
    pytest.fail("no embedded file-host server is running")


async def test_unexpected_exit_calls_the_callback() -> None:
    exited = asyncio.Event()
    handle = await start_file_host(
        settings_override(mode="local", store={"file_host_port": None}),
        on_unexpected_exit=exited.set,
    )
    # The loop reads this on its next tick, so serving dies mid-flight.
    _running_server().server_state = None  # type: ignore[assignment]
    try:
        await asyncio.wait_for(exited.wait(), 5)
    finally:
        await handle.stop()
    assert exited.is_set()


async def test_requested_stop_does_not_call_the_callback() -> None:
    calls: list[str] = []
    handle = await start_file_host(
        settings_override(mode="local", store={"file_host_port": None}),
        on_unexpected_exit=lambda: calls.append("exit"),
    )
    await handle.stop()
    # The done callback was queued when the serve task finished; one yield runs it.
    await asyncio.sleep(0)
    assert calls == []
