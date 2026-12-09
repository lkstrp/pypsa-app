"""Triage reproductions for configfile staging."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from runner import control
from runner.backend import ShellBackend
from runner.errors import LaunchError
from runner.models import JobCreate
from runner.transport import CommandResult
from tests.runner.test_backend_fake import JOB_ID, _config
from tests.support.fakes.transport import FakeTransport

if TYPE_CHECKING:
    from pathlib import Path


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
