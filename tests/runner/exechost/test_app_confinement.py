"""Paths the caller sends are confined to the configured `projects_root`."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from runner.calls._call import ExecResult
from runner.calls._policy import MountPolicy
from tests.runner.exechost.helpers import (
    backend,
    backend_with_envs,
    env_store,
    project_with_lock,
    workdir,
)
from tests.support.fakes.exec_host import ExecutorRuntime, exec_host_http
from tests.support.fakes.transport import FakeTransport

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator
    from pathlib import Path

    from runner.calls._call import Call


def _call(cwd: str) -> dict[str, object]:
    return {"argv": ["echo", "hi"], "cwd": cwd, "timeout": 10, "output_cap": 1000}


@pytest.mark.parametrize("cwd", ["{tmp}", "{root}/..", ".", "{root}/escape"])
async def test_a_stream_cwd_outside_the_root_is_403(cwd: str, tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (root / "escape").symlink_to(tmp_path)
    async with exec_host_http(projects_root=root) as http:
        response = await http.post(
            "/calls/stream", json=_call(cwd.format(tmp=tmp_path, root=root))
        )

    assert response.status_code == 403
    assert response.json()["error"] == "PathOutsideRootError"
    assert str(root) not in response.json()["detail"]


async def test_run_cwd_inside_root_works(tmp_path: Path) -> None:
    (tmp_path / "p").mkdir()
    async with exec_host_http(projects_root=tmp_path) as http:
        response = await http.post("/calls/stream", json=_call(str(tmp_path / "p")))

    assert response.status_code == 200


@pytest.mark.parametrize("workdir_param", ["project", "/etc"])
async def test_a_workdir_query_outside_the_root_is_403(
    workdir_param: str, tmp_path: Path
) -> None:
    async with exec_host_http(projects_root=tmp_path) as http:
        response = await http.get("/jobs/job-1", params={"workdir": workdir_param})

    assert response.status_code == 403


async def test_put_job_workdir_outside_root_is_403(tmp_path: Path) -> None:
    async with exec_host_http(
        backend(FakeTransport(live_on_spawn=True)), projects_root=tmp_path
    ) as http:
        response = await http.put("/jobs/job-1", json={"workdir_path": "/etc"})

    assert response.status_code == 403
    assert response.json()["error"] == "PathOutsideRootError"


async def test_workdir_inside_root_reaches_the_shell(tmp_path: Path) -> None:
    async with exec_host_http(projects_root=tmp_path) as http:
        response = await http.get("/jobs/nope", params={"workdir": workdir(tmp_path)})

    assert response.status_code == 404


@pytest.mark.parametrize("suffix", ["", "/", "/p/.."])
async def test_the_root_itself_is_403(suffix: str, tmp_path: Path) -> None:
    root = tmp_path / "root"
    (root / "p").mkdir(parents=True)
    async with exec_host_http(projects_root=root) as http:
        run = await http.post("/calls/stream", json=_call(f"{root}{suffix}"))
        job = await http.get("/jobs/job-1", params={"workdir": f"{root}{suffix}"})

    assert run.status_code == 403
    assert job.status_code == 403


async def test_nul_byte_path_is_403(tmp_path: Path) -> None:
    async with exec_host_http(projects_root=tmp_path) as http:
        run = await http.post("/calls/stream", json=_call(f"{tmp_path}/a\x00b"))
        job = await http.get("/jobs/job-1", params={"workdir": f"{tmp_path}/a\x00b"})

    assert run.status_code == 403
    assert job.status_code == 403


async def test_ensure_env_workdir_outside_root_is_403(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    store, _ = env_store(tmp_path)
    outside = project_with_lock(tmp_path, "outside")
    async with exec_host_http(backend_with_envs(store), projects_root=root) as http:
        response = await http.post("/envs/ensure", json={"workdir": str(outside)})

    assert response.status_code == 403
    assert response.json()["error"] == "PathOutsideRootError"
    assert not (tmp_path / "pixi" / "envs").exists()


class _RecordingExecutor:
    """Records each call it is handed and finishes it at once."""

    def __init__(self) -> None:
        self.calls: list[Call] = []

    async def stream(self, call: Call) -> AsyncGenerator[str | ExecResult]:
        self.calls.append(call)
        yield ExecResult(
            exit_code=0, stdout="", stderr="", truncated=False, timed_out=False
        )


def _record_call(
    cwd: Path, *records: Path, workdir_readonly: bool = False
) -> dict[str, object]:
    policy = {
        "readonly_paths": [str(record) for record in records],
        "workdir_readonly": workdir_readonly,
    }
    return {**_call(str(cwd)), "policy": policy}


async def test_a_record_path_linked_out_of_the_workdir_is_403(tmp_path: Path) -> None:
    root = tmp_path / "root"
    project = root / "a"
    project.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    record = project / "x.record"
    record.symlink_to(outside)
    async with exec_host_http(projects_root=root) as http:
        response = await http.post("/calls/stream", json=_record_call(project, record))

    assert response.status_code == 403
    assert response.json()["error"] == "PathOutsideRootError"
    assert "inside the project directory" in response.json()["detail"]
    assert str(tmp_path) not in response.json()["detail"]


async def test_a_record_path_in_another_project_is_403(tmp_path: Path) -> None:
    project = tmp_path / "a"
    project.mkdir()
    other = tmp_path / "b" / "x.record"
    other.mkdir(parents=True)
    async with exec_host_http(projects_root=tmp_path) as http:
        response = await http.post("/calls/stream", json=_record_call(project, other))

    assert response.status_code == 403


async def test_a_record_swapped_for_an_outside_link_between_calls_is_403(
    tmp_path: Path,
) -> None:
    project = tmp_path / "a"
    record = project / "networks" / "x.record"
    record.mkdir(parents=True)
    other = tmp_path / "b"
    other.mkdir()
    call = _record_call(project, record)
    async with exec_host_http(projects_root=tmp_path) as http:
        before = await http.post("/calls/stream", json=call)
        record.rmdir()
        record.symlink_to(other)
        after = await http.post("/calls/stream", json=call)

    assert before.status_code == 200
    assert after.status_code == 403


async def test_record_paths_reach_the_executor_resolved_and_in_order(
    tmp_path: Path,
) -> None:
    project = tmp_path / "a"
    real = project / "cache" / "x.record"
    real.mkdir(parents=True)
    link = project / "x.record"
    link.symlink_to(real)
    plain = project / "a.record"
    plain.mkdir()
    executor = _RecordingExecutor()
    call = _record_call(project, link, plain, workdir_readonly=True)
    async with exec_host_http(
        runtime=ExecutorRuntime(executor), projects_root=tmp_path
    ) as http:
        response = await http.post("/calls/stream", json=call)

    assert response.status_code == 200
    [received] = executor.calls
    assert received.policy == MountPolicy(
        readonly_paths=(str(real.resolve()), str(plain.resolve())),
        workdir_readonly=True,
    )
