"""The `/jobs` routes over a `ShellBackend` on a fake transport."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import TYPE_CHECKING

from runner import _control as control
from runner._errors import RunnerBusyError, TransportError, VmStartError
from runner.calls._runtime import ProcessRuntime
from runner.exechost._app import build_surfaces, create_app
from runner.exechost._wire import ERROR_STATUS, ErrorBody, error_body, exception_for
from tests.runner.exechost.helpers import (
    SECRET,
    backend,
    disconnect_mid_request,
    project_with_lock,
    settings,
    workdir,
)
from tests.runner.helpers import prepend_path
from tests.support.fakes.exec_host import exec_host_http
from tests.support.fakes.transport import FakeTransport
from tests.support.pixi import write_fake_pixi
from tests.support.waiting import async_wait_for

if TYPE_CHECKING:
    import pytest

    from runner._models import JobCreate


async def test_put_twice_is_201_then_200(tmp_path: Path) -> None:
    wd = workdir(tmp_path)
    transport = FakeTransport(live_on_spawn=True)
    async with exec_host_http(backend(transport), projects_root=tmp_path) as http:
        first = await http.put("/jobs/job-1", json={"workdir_path": wd})
        second = await http.put("/jobs/job-1", json={"workdir_path": wd})

    assert first.status_code == 201
    assert second.status_code == 200
    assert first.json()["job_id"] == "job-1"
    assert first.json()["state"] == "queued"


class _HangsFirstSpawn(FakeTransport):
    """The first spawn starts the job, then never returns."""

    def __init__(self) -> None:
        super().__init__(live_on_spawn=True)
        self.started = asyncio.Event()

    async def spawn_detached(
        self,
        script: str,
        *,
        job_id: str,
        workdir: str,
        max_duration: float | None = None,
    ) -> None:
        await super().spawn_detached(
            script, job_id=job_id, workdir=workdir, max_duration=max_duration
        )
        if not self.started.is_set():
            self.started.set()
            await asyncio.Event().wait()


async def test_a_disconnect_mid_create_undoes_the_launch_and_a_retry_launches_once(
    tmp_path: Path,
) -> None:
    wd = workdir(tmp_path)
    transport = _HangsFirstSpawn()
    shell = backend(transport)
    app = create_app(settings(tmp_path), shell=shell, runtime=ProcessRuntime())
    payload = json.dumps({"workdir_path": wd}).encode()

    await disconnect_mid_request(app, "PUT", "/jobs/job-1", payload, transport.started)

    control_dir = str(control.control_dir(wd, "job-1"))
    assert transport.alive_jobs == set()
    assert [path for path in transport.files if path.startswith(control_dir)] == []

    async with exec_host_http(shell, projects_root=tmp_path) as http:
        retry = await http.put("/jobs/job-1", json={"workdir_path": wd})
        again = await http.put("/jobs/job-1", json={"workdir_path": wd})

    assert (retry.status_code, again.status_code) == (201, 200)
    assert len(transport.spawned) == 2  # the abandoned spawn and one retry
    assert transport.alive_jobs == {"job-1"}


async def test_a_run_sees_no_secret_of_the_exec_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EXEC_HOST_SECRET", SECRET)
    argv_log = tmp_path / "argv.log"
    tools = tmp_path / "tools"
    tools.mkdir()
    write_fake_pixi(tools, argv_log=argv_log, echo_env=["EXEC_HOST_SECRET", "PATH"])
    prepend_path(monkeypatch, tools)
    project = project_with_lock(tmp_path)
    shell, _, _ = build_surfaces(settings(tmp_path))
    exitcode = Path(control.control_file(str(project), "job-1", control.EXIT_FILE))
    async with exec_host_http(shell, projects_root=tmp_path) as http:
        await http.put("/jobs/job-1", json={"workdir_path": str(project)})
        await async_wait_for(lambda: exitcode.exists() or None, timeout=30)

    logged = argv_log.read_text().splitlines()
    assert "EXEC_HOST_SECRET=" in logged
    assert f"PATH={os.environ['PATH']}" in logged


async def test_status_tail_cancel_delete_round_trip(tmp_path: Path) -> None:
    wd = workdir(tmp_path)
    transport = FakeTransport(live_on_spawn=True)
    console = str(control.control_file(wd, "job-1", control.CONSOLE_LOG))
    async with exec_host_http(backend(transport), projects_root=tmp_path) as http:
        await http.put("/jobs/job-1", json={"workdir_path": wd})
        transport.files[console] = b"hello\n"
        status = await http.get("/jobs/job-1", params={"workdir": wd})
        tail = await http.get(
            "/jobs/job-1/tail",
            params={"workdir": wd, "stream": "console", "offset": 0, "limit": 99},
        )
        cancel = await http.post("/jobs/job-1/cancel", params={"workdir": wd})
        deleted = await http.delete("/jobs/job-1", params={"workdir": wd})

    assert status.json()["state"] == "running"
    assert tail.json()["data"] == "hello\n"
    assert cancel.status_code == 200
    assert deleted.status_code == 204


async def test_status_of_a_corrupt_exit_file_is_200_exited(tmp_path: Path) -> None:
    wd = workdir(tmp_path)
    transport = FakeTransport()
    transport.files[str(control.control_file(wd, "job-1", control.RUN_SCRIPT))] = (
        b"#!/bin/bash\n"
    )
    transport.files[str(control.control_file(wd, "job-1", control.EXIT_FILE))] = (
        b"garbage"
    )
    async with exec_host_http(backend(transport), projects_root=tmp_path) as http:
        response = await http.get("/jobs/job-1", params={"workdir": wd})

    assert response.status_code == 200
    assert response.json()["state"] == "exited"
    assert response.json()["exit_code"] is None


async def test_unknown_job_is_404(tmp_path: Path) -> None:
    wd = workdir(tmp_path)
    async with exec_host_http(projects_root=tmp_path) as http:
        response = await http.get("/jobs/nope", params={"workdir": wd})

    assert response.status_code == 404
    assert response.json()["error"] == "JobNotFoundError"


async def test_running_sibling_is_409(tmp_path: Path) -> None:
    wd = workdir(tmp_path)
    transport = FakeTransport(live_on_spawn=True)
    sibling = str(control.control_file(wd, "job-0", control.RUN_SCRIPT))
    transport.files[sibling] = b"#!/bin/bash\n"
    transport.files[sibling.rsplit("/", 1)[0] + f"/{control.PID_FILE}"] = b"1"
    transport.alive_jobs.add("job-0")
    async with exec_host_http(backend(transport), projects_root=tmp_path) as http:
        response = await http.put("/jobs/job-1", json={"workdir_path": wd})

    assert response.status_code == 409
    assert response.json()["error"] == "WorkdirBusyError"


async def test_runner_busy_is_503(tmp_path: Path) -> None:
    wd = workdir(tmp_path)

    class Busy:
        async def create(self, job_id: str, spec: JobCreate) -> None:
            raise RunnerBusyError

        async def start(self) -> None: ...
        async def stop(self) -> None: ...

    async with exec_host_http(Busy(), projects_root=tmp_path) as http:
        response = await http.put("/jobs/job-1", json={"workdir_path": wd})

    assert response.status_code == 503
    assert response.json()["error"] == "RunnerBusyError"


def test_error_body_round_trips_through_exception_for() -> None:
    mapped = error_body(VmStartError("boom"))
    assert mapped is not None
    status, body = mapped

    rebuilt = exception_for(body)

    assert status == 502
    assert isinstance(rebuilt, VmStartError)
    assert rebuilt.detail == "boom"
    assert type(exception_for(ErrorBody(error="Nope", detail="x"))) is TransportError


async def test_health_reports_a_degraded_transport(tmp_path: Path) -> None:
    transport = FakeTransport(live_on_spawn=True)
    transport.probe_detail = "KVM is not available on this host"
    async with exec_host_http(backend(transport), projects_root=tmp_path) as http:
        response = await http.get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "degraded"
    assert body["transport"] is False
    assert body["detail"] == "KVM is not available on this host"


def test_exception_for_rebuilds_every_table_class() -> None:
    for cls in ERROR_STATUS:
        rebuilt = exception_for(ErrorBody(error=cls.__name__, detail="d"))
        assert type(rebuilt) is cls
