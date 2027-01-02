"""Every route but `/health` demands the bearer secret."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from runner._backend import ShellBackend
from runner._config import RunnerConfig
from runner._errors import ExecutorError
from runner._models import JobCreate
from runner.calls._runtime import ProcessRuntime
from runner.exechost._app import create_app
from tests.runner.exechost.helpers import (
    SECRET,
)
from tests.support.asgi import answer_unread
from tests.support.fakes.exec_host import (
    DEFAULT_AUTH,
    exec_host_http,
    exec_host_over_asgi,
    exec_host_settings,
)
from tests.support.fakes.transport import FakeTransport

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

MIB = 1024 * 1024


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong-wrong-wrong-wrong"},
        {"Authorization": f"Basic {SECRET}"},
        {"Authorization": SECRET},
    ],
)
async def test_bad_bearer_is_401(headers: dict[str, str], tmp_path: Path) -> None:
    async with exec_host_http(headers=headers, projects_root=tmp_path) as http:
        response = await http.get("/jobs/j", params={"workdir": str(tmp_path / "w")})
        call = await http.post(
            "/calls/stream",
            json={
                "argv": ["true"],
                "cwd": str(tmp_path),
                "timeout": 5,
                "output_cap": 100,
            },
        )

    assert response.status_code == 401
    assert response.json()["error"] == "UnauthorizedError"
    assert call.status_code == 401


async def test_health_needs_no_bearer(tmp_path: Path) -> None:
    async with exec_host_http(headers={}, projects_root=tmp_path) as http:
        response = await http.get("/health")

    assert response.status_code == 200
    assert response.json()["runtime"] == "unsafe-process"


async def test_a_request_expecting_another_runtime_is_refused(tmp_path: Path) -> None:
    headers = {**DEFAULT_AUTH, "X-Exec-Runtime": "microvm"}
    async with exec_host_http(headers=headers, projects_root=tmp_path) as http:
        job = await http.put("/jobs/j", json={"workdir_path": str(tmp_path / "w")})
        call = await http.post(
            "/calls/stream",
            json={
                "argv": ["true"],
                "cwd": str(tmp_path),
                "timeout": 5,
                "output_cap": 100,
            },
        )

    assert job.status_code == 503
    assert job.json()["error"] == "RuntimeUnavailableError"
    assert "unsafe-process" in job.json()["detail"]
    assert call.status_code == 503
    assert not (tmp_path / "w").exists()


async def test_a_runtime_mismatch_leaves_read_and_cleanup_routes_open(
    tmp_path: Path,
) -> None:
    headers = {**DEFAULT_AUTH, "X-Exec-Runtime": "microvm"}
    params = {"workdir": str(tmp_path / "w")}
    async with exec_host_http(headers=headers, projects_root=tmp_path) as http:
        status = await http.get("/jobs/j", params=params)
        delete = await http.delete("/jobs/j", params=params)
        create = await http.put("/jobs/j", json={"workdir_path": str(tmp_path / "w")})

    assert status.status_code == 404
    assert delete.status_code in {204, 404}
    assert create.status_code == 503


async def test_a_request_expecting_the_hosts_runtime_passes(tmp_path: Path) -> None:
    headers = {**DEFAULT_AUTH, "X-Exec-Runtime": "unsafe-process"}
    async with exec_host_http(headers=headers, projects_root=tmp_path) as http:
        response = await http.get("/jobs/j", params={"workdir": str(tmp_path / "w")})

    assert response.status_code == 404


@pytest.mark.parametrize(
    ("method", "path"),
    [("PUT", "/jobs/x"), ("POST", "/calls/stream"), ("POST", "/envs/ensure")],
)
async def test_a_body_without_the_secret_is_never_read(
    method: str, path: str, tmp_path: Path
) -> None:
    answer = await answer_unread(
        create_app(exec_host_settings(tmp_path)),
        method,
        path,
        {"content-type": "application/json"},
    )

    assert answer.status == 401
    assert answer.headers["www-authenticate"] == "Bearer"


async def test_a_body_over_16_mib_is_413_with_the_secret(tmp_path: Path) -> None:
    async def chunks() -> AsyncIterator[bytes]:
        for _ in range(17):
            yield b" " * MIB

    async with exec_host_http(projects_root=tmp_path) as http:
        declared = await http.put("/jobs/x", content=b" " * (16 * MIB + 1))
        chunked = await http.put("/jobs/x", content=chunks())
        health = await http.request("GET", "/health", content=b" " * (16 * MIB + 1))

    for response in (declared, chunked, health):
        assert response.status_code == 413
        assert response.json() == {
            "error": "ExecutorError",
            "detail": "Request body too large. Maximum: 16 MB",
        }


async def test_the_client_raises_executor_error_for_a_body_over_the_limit(
    tmp_path: Path,
) -> None:
    shell = ShellBackend(FakeTransport(), RunnerConfig(local_runtime="unsafe-process"))
    spec = JobCreate(workdir_path=str(tmp_path), keep=["x" * (16 * MIB)])
    async with exec_host_over_asgi(
        shell, ProcessRuntime(), exec_host_settings(tmp_path)
    ) as client:
        with pytest.raises(ExecutorError, match="Maximum: 16 MB"):
            await client.create("x", spec)
