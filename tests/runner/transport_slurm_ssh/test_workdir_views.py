"""`SlurmSshTransport`'s workdir views, over the fake `ssh` shim."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from tests.runner.transport_slurm_ssh.helpers import PROJECT

if TYPE_CHECKING:
    from collections.abc import Callable

    from runner._transports.slurm_ssh import SlurmSshTransport

pytestmark = pytest.mark.skipif(
    shutil.which("rsync") is None, reason="rsync is not installed"
)


async def test_read_workdir_tail_reads_the_mirror_path_and_none_outside_it(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path
) -> None:
    transport = make_transport()
    mirror = Path(await transport.mirror())
    (mirror / "logs").mkdir(parents=True)
    (mirror / "logs" / "x.log").write_text("0123456789")

    assert await transport.read_workdir_tail(str(workdir), "logs/x.log", 4) == "6789"
    assert await transport.read_workdir_tail(str(workdir), "logs/none.log", 4) is None
    assert await transport.read_workdir_tail(str(workdir), "../x.log", 4) is None
    assert await transport.read_workdir_tail(str(workdir), "/etc/hosts", 4) is None


async def test_workdir_relative_maps_a_symlink_resolved_mirror_prefix(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path
) -> None:
    transport = make_transport()
    basename = Path(await transport.mirror()).name

    assert (
        await transport.workdir_relative(
            str(workdir), f"/beegfs/scratch/u/{basename}/logs/x.log"
        )
        == "logs/x.log"
    )
    assert await transport.workdir_relative(str(workdir), "logs/x.log") == "logs/x.log"


async def test_workdir_relative_ignores_a_lookalike_directory_name(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path
) -> None:
    transport = make_transport()
    lookalike = f"{workdir.name}-{PROJECT}"

    assert (await transport.mirror()).rsplit("/", 1)[1] != lookalike
    assert (
        await transport.workdir_relative(str(workdir), f"/x/{lookalike}/logs/x.log")
        is None
    )
