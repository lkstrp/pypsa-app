"""`LocalExec` over real subprocesses: env filtering, budgets, duration cap, workdir."""

from __future__ import annotations

from pathlib import Path

import pytest

from runner._env import subprocess_env
from runner._errors import ExecBudgetError, WorkdirReadonlyError
from runner._local import LocalExec
from runner._transports.process import ProcessTransport
from runner.calls._budget import TurnBudget
from runner.calls._call import Call, collect
from runner.calls._policy import MountPolicy
from tests.runner.helpers import write_executable
from tests.support.git import git
from tests.support.waiting import async_wait_for

JOB_ID = "job-1"
PARENT = {
    "PATH": "/usr/bin:/bin",
    "HOME": "/home/someone",
    "HTTPS_PROXY": "http://proxy:3128",
    "GRB_LICENSE_FILE": "/lic/gurobi.lic",
    "FOO_KEY": "k",
    "X_SECRET": "s",
    "GH_TOKEN": "t",
    "DB_PASSWORD": "p",
    "PYPSA_APP_DATA_DIR": "/data",
    "EXEC_HOST_SECRET": "s",
    "lower_key": "k",
    "pypsa_app_data_dir": "/data",
    "exec_host_max_vms": "3",
    "PYTHON_DOTENV_DISABLED": "1",
}
BUDGET = TurnBudget(calls_per_turn=2, call_seconds=1, turn_seconds=60, output_cap=64)


def _seam(budget: TurnBudget = BUDGET) -> LocalExec:
    return LocalExec(env=subprocess_env(PARENT), budget=budget)


def _call(argv: list[str], cwd: Path, **kw: object) -> Call:
    return Call(argv=argv, cwd=cwd, timeout=30, output_cap=10_000, **kw)


def _assert_filtered(lines: dict[str, str]) -> None:
    for gone in (
        "FOO_KEY",
        "X_SECRET",
        "GH_TOKEN",
        "DB_PASSWORD",
        "PYPSA_APP_DATA_DIR",
        "EXEC_HOST_SECRET",
        "lower_key",
        "pypsa_app_data_dir",
        "exec_host_max_vms",
        "PYTHON_DOTENV_DISABLED",
    ):
        assert gone not in lines
    assert lines["PATH"] == PARENT["PATH"]
    assert lines["HOME"] == PARENT["HOME"]
    assert lines["HTTPS_PROXY"] == PARENT["HTTPS_PROXY"]
    assert lines["GRB_LICENSE_FILE"] == PARENT["GRB_LICENSE_FILE"]


def _parse_env(text: str) -> dict[str, str]:
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)


def test_denied_prefixes_and_suffixes_ignore_case() -> None:
    env = subprocess_env(PARENT)
    assert set(env) == {"PATH", "HOME", "HTTPS_PROXY", "GRB_LICENSE_FILE"}


async def test_a_transport_without_an_env_filters_the_process_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("lower_token", "t")
    monkeypatch.setenv("GRB_LICENSE_FILE", "/lic/gurobi.lic")

    result = await ProcessTransport(launch_timeout=10).run("env")

    env = _parse_env(result.stdout)
    assert "lower_token" not in env
    assert env["GRB_LICENSE_FILE"] == "/lic/gurobi.lic"


def test_env_is_a_read_only_copy() -> None:
    seam = _seam()
    with pytest.raises(TypeError):
        seam.env["NEW"] = "x"
    assert seam.confinement == "none"


def test_surface_is_cached_and_budgeted() -> None:
    seam = _seam()
    assert seam.surface() is seam.surface()
    assert seam.surface().turn_budget is BUDGET


class TestToolCall:
    async def test_env_is_filtered(self, tmp_path: Path) -> None:
        # Absolute env so the PATH under test is the seam's own.
        seam = LocalExec(
            env=subprocess_env(PARENT),
            budget=TurnBudget(10, 10, 60, 100_000),
        )
        result = await collect(
            seam.surface().for_turn().executor, _call(["/usr/bin/env"], tmp_path)
        )
        _assert_filtered(_parse_env(result.stdout))

    async def test_runs_in_cwd(self, tmp_path: Path) -> None:
        result = await collect(
            _seam().surface().for_turn().executor, _call(["/bin/pwd"], tmp_path)
        )
        assert Path(result.stdout.strip()).resolve() == tmp_path.resolve()

    async def test_call_seconds_times_out(self, tmp_path: Path) -> None:
        result = await collect(
            _seam().surface().for_turn().executor,
            _call(["/bin/sleep", "30"], tmp_path),
        )
        assert result.timed_out is True

    async def test_third_call_is_refused(self, tmp_path: Path) -> None:
        executor = _seam().surface().for_turn().executor
        for _ in range(2):
            await collect(executor, _call(["/usr/bin/true"], tmp_path))
        with pytest.raises(ExecBudgetError):
            await collect(executor, _call(["/usr/bin/true"], tmp_path))

    async def test_output_is_clamped(self, tmp_path: Path) -> None:
        result = await collect(
            _seam().surface().for_turn().executor,
            _call(["/usr/bin/env"], tmp_path),
        )
        # The cap is on whole lines: the line that crosses it is the last one kept.
        assert "HTTPS_PROXY" in result.stdout
        assert "GRB_LICENSE_FILE" not in result.stdout

    async def test_live_run_workdir_is_refused(self, tmp_path: Path) -> None:
        call = _call(
            ["/usr/bin/true"], tmp_path, policy=MountPolicy(workdir_readonly=True)
        )
        with pytest.raises(WorkdirReadonlyError):
            await collect(_seam().surface().for_turn().executor, call)


class TestRun:
    async def test_run_env_is_filtered(self, tmp_path: Path) -> None:
        out = tmp_path / "env.out"
        script = write_executable(
            tmp_path,
            "run.sh",
            f'#!/bin/bash\n/usr/bin/env > "{out}.tmp"\nmv "{out}.tmp" "{out}"\n',
        )
        workdir = tmp_path / "work"
        workdir.mkdir()
        await (
            _seam()
            .transport(10.0)
            .spawn_detached(str(script), job_id=JOB_ID, workdir=str(workdir))
        )
        text = await async_wait_for(
            lambda: (out.exists() and out.read_text()) or None,
            timeout=15.0,
            message="env output never appeared",
        )
        _assert_filtered(_parse_env(text))

    async def test_max_duration_ends_the_run(self, tmp_path: Path) -> None:
        from runner import _control as control

        workdir = tmp_path / "work"
        workdir.mkdir()
        pid_path = Path(control.control_dir(str(workdir), JOB_ID)) / control.PID_FILE
        pid_path.parent.mkdir(parents=True)
        script = write_executable(
            tmp_path, "run.sh", f'#!/bin/bash\necho $$ > "{pid_path}"\nsleep 60\n'
        )
        transport = _seam().transport(10.0)
        await transport.spawn_detached(
            str(script), job_id=JOB_ID, workdir=str(workdir), max_duration=1
        )

        async def dead() -> bool | None:
            return (not await transport.is_alive(JOB_ID, str(workdir))) or None

        await async_wait_for(dead, timeout=15.0, message="run outlived max_duration")


@pytest.fixture
def plain_subfolder(tmp_path: Path) -> Path:
    """A folder without git of its own, inside a repository."""
    outer = tmp_path / "outer"
    sub = outer / "sub"
    (sub / "deeper").mkdir(parents=True)
    git("init", "-b", "main", cwd=outer)
    git("commit", "--allow-empty", "-m", "first", cwd=outer)
    return sub


async def test_a_call_never_finds_the_surrounding_repository(
    plain_subfolder: Path,
) -> None:
    for argv in (
        ["git", "rev-parse", "HEAD"],
        ["bash", "-c", "cd deeper && git rev-parse HEAD"],
    ):
        seam = LocalExec(env=subprocess_env(), budget=BUDGET)
        result = await collect(seam.surface().executor, _call(argv, plain_subfolder))

        assert result.exit_code != 0
        assert "not a git repository" in result.stderr


async def test_a_run_never_finds_the_surrounding_repository(
    plain_subfolder: Path,
) -> None:
    transport = ProcessTransport(launch_timeout=10)
    script = plain_subfolder / "run.sh"
    script.write_text("git rev-parse HEAD > out 2>&1; echo $? > code\n")

    command = await transport.run("git rev-parse HEAD", cwd=str(plain_subfolder))
    await transport.spawn_detached(
        str(script), job_id=JOB_ID, workdir=str(plain_subfolder)
    )

    async def code() -> str | None:
        path = plain_subfolder / "code"
        return path.read_text().strip() or None if path.is_file() else None

    assert command.exit_status != 0
    assert await async_wait_for(code, timeout=10) != "0"
