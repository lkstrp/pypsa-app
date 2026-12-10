"""Triage reproductions for configfile staging."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from runner import control
from runner.backend import ShellBackend
from runner.config import RunnerConfig
from runner.errors import LaunchError
from runner.models import JobCreate
from runner.transport import CommandResult
from tests.support.fakes.transport import FakeTransport

if TYPE_CHECKING:
    from pathlib import Path

JOB_ID = "job-1"


def _config() -> RunnerConfig:
    return RunnerConfig(local_runtime="unsafe-process")


def _transport() -> FakeTransport:
    transport = FakeTransport(live_on_spawn=True)
    transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
    transport.responses["status --porcelain"] = CommandResult(0, "", "")
    return transport


async def test_other_runs_store_token_is_not_staged(tmp_path: Path) -> None:
    token = tmp_path / ".pypsa-app" / "runs" / "other" / control.STORE_TOKEN_FILE
    token.parent.mkdir(parents=True)
    token.write_bytes(b"bearer-of-other-run\n")
    transport = _transport()
    backend = ShellBackend(transport, _config())

    with pytest.raises(LaunchError):
        await backend.create(
            JOB_ID,
            JobCreate(
                workdir_path=str(tmp_path),
                configfile=f".pypsa-app/runs/other/{control.STORE_TOKEN_FILE}",
            ),
        )
    assert b"bearer-of-other-run\n" not in transport.files.values()


async def test_symlinked_app_dir_configfile_is_refused(tmp_path: Path) -> None:
    secret = tmp_path / "outside-secret"
    secret.write_bytes(b"hub-secret\n")
    workdir = tmp_path / "wd"
    link = workdir / ".pypsa-app" / "sessions" / "s1" / "runs" / "1" / "config.yaml"
    link.parent.mkdir(parents=True)
    link.symlink_to(secret)
    transport = _transport()
    backend = ShellBackend(transport, _config())

    with pytest.raises(LaunchError):
        await backend.create(
            JOB_ID,
            JobCreate(
                workdir_path=str(workdir),
                configfile=".pypsa-app/sessions/s1/runs/1/config.yaml",
            ),
        )
    assert b"hub-secret\n" not in transport.files.values()


async def test_symlinked_app_dir_parent_is_refused(tmp_path: Path) -> None:
    outside = tmp_path / "outside" / "runs" / "1"
    outside.mkdir(parents=True)
    (outside / "config.yaml").write_bytes(b"hub-secret\n")
    workdir = tmp_path / "wd"
    sessions = workdir / ".pypsa-app" / "sessions"
    sessions.mkdir(parents=True)
    (sessions / "s1").symlink_to(tmp_path / "outside")
    transport = _transport()
    backend = ShellBackend(transport, _config())

    with pytest.raises(LaunchError):
        await backend.create(
            JOB_ID,
            JobCreate(
                workdir_path=str(workdir),
                configfile=".pypsa-app/sessions/s1/runs/1/config.yaml",
            ),
        )
    assert b"hub-secret\n" not in transport.files.values()
