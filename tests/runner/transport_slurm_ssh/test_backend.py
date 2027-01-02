"""`ShellBackend` over `SlurmSshTransport`, over the fake `ssh`/`rsync`/Slurm shims."""

from __future__ import annotations

import shutil
import uuid
from typing import TYPE_CHECKING

import pytest

from runner import _control as control
from runner._backend import ShellBackend
from runner._config import RunnerConfig
from runner._errors import WorkdirBusyError
from runner._models import JobCreate, SiteStore
from runner._transport import PS_COMMAND
from tests.runner.transport_slurm_ssh.helpers import JOB_ID, _rctl
from tests.support.pixi import write_fake_pixi
from tests.support.runner import wait_for_state

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from runner._transports.slurm_ssh import SlurmSshTransport

pytestmark = pytest.mark.skipif(
    shutil.which("rsync") is None, reason="rsync is not installed"
)


def _spec(workdir: Path) -> JobCreate:
    """A site-store spec: the mirror holds no checkout, the cluster materialises it."""
    return JobCreate(
        workdir_path=str(workdir), site_store=SiteStore(project_id="project")
    )


@pytest.fixture
def shell(
    make_transport: Callable[..., SlurmSshTransport], remote_root: Path
) -> ShellBackend:
    pixi_dir = remote_root / ".pixi" / "bin"
    pixi_dir.mkdir(parents=True)
    write_fake_pixi(pixi_dir, sleep=30.0)
    config = RunnerConfig(
        local_runtime="slurm",
        pixi_path=str(pixi_dir / "pixi"),
        site_tier=str(remote_root / ".cache"),
        launch_timeout=10.0,
    )
    return ShellBackend(make_transport(), config)


async def test_create_queues_a_run_with_its_script_in_the_mirrors_control_dir(
    shell: ShellBackend,
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
) -> None:
    status, created = await shell.create(JOB_ID, _spec(workdir))

    assert created is True
    assert status.state == "queued"
    mirror = await make_transport().mirror()
    run_sh = _rctl(mirror) / "run.sh"
    assert f"CTL={_rctl(mirror)}" in run_sh.read_text()
    await shell.cancel(JOB_ID, str(workdir))


async def test_finished_siblings_share_one_process_list_and_one_queue_read(
    shell: ShellBackend, workdir: Path, shim_dir: Path
) -> None:
    transport = shell._transport
    for index in range(3):
        for name, text in (
            (control.RUN_SCRIPT, ""),
            (control.EXIT_FILE, "0"),
            (control.SLURM_RUNS_FILE, f"{uuid.UUID(int=index)}\n"),
        ):
            path = control.control_file(str(workdir), f"done-{index}", name)
            await transport.write_file(str(path), text)

    await shell._check_no_live_siblings(JOB_ID, str(workdir))

    calls = (shim_dir / "calls.log").read_text().splitlines()
    assert len([c for c in calls if c.startswith("squeue ")]) == 1
    assert len([c for c in calls if c == f"ssh {PS_COMMAND}"]) == 1


async def test_second_create_while_the_first_runs_is_refused(
    shell: ShellBackend, workdir: Path
) -> None:
    await shell.create(JOB_ID, _spec(workdir))
    await wait_for_state(shell, JOB_ID, str(workdir), "running", timeout=20.0)

    try:
        with pytest.raises(WorkdirBusyError):
            await shell.create("job-2", _spec(workdir))
    finally:
        await shell.cancel(JOB_ID, str(workdir))
