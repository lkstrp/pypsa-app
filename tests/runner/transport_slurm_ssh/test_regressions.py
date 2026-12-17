"""`SlurmSshTransport` review follow-ups, over the fake `ssh`/`rsync`/Slurm shims."""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING

import pytest

from runner import _control as control
from runner._errors import (
    TransportError,
)
from tests.runner.transport_slurm_ssh.helpers import JOB_ID, EnvRig

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from runner._transports.slurm_envs import RemoteEnvStore
    from runner._transports.slurm_ssh import (
        SlurmSshTransport,
    )

pytestmark = pytest.mark.skipif(
    shutil.which("rsync") is None, reason="rsync is not installed"
)


# --- review follow-ups ------------------------------------------------------


async def test_tilde_pixi_cache_dir_resolves_against_the_login_nodes_home(
    make_envs: Callable[..., RemoteEnvStore],
    rig: EnvRig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig.place_pixi()
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(tmp_path)

    await make_envs(pixi_cache_dir="~/pixi-cache").ensure_env(str(rig.workdir))

    (call,) = rig.sruns
    assert f"PIXI_CACHE_DIR={home}/pixi-cache" in call
    assert (home / "pixi-cache").is_dir()
    assert not (tmp_path / "~").exists()


async def test_ensure_env_ready_check_ignores_a_pypsa_app_segment_in_the_root(
    make_envs: Callable[..., RemoteEnvStore],
    rig: EnvRig,
    tmp_path: Path,
) -> None:
    root = tmp_path / "a" / control.APP_DIR / "remote"
    root.mkdir(parents=True)
    rig.remote_root = root
    rig.place_pixi()
    envs = make_envs(remote_root=str(root))

    first = await envs.ensure_env(str(rig.workdir))
    second = await envs.ensure_env(str(rig.workdir))

    assert first == second
    assert len(rig.sruns) == 1


async def test_is_alive_an_empty_pid_file_falls_back_to_the_launch_window(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path
) -> None:
    transport = make_transport(launch_timeout=10.0)
    await transport.write_file(
        str(control.control_file(str(workdir), JOB_ID, "run.sh")), "true\n"
    )
    await transport.write_file(
        str(control.control_file(str(workdir), JOB_ID, control.PID_FILE)), ""
    )

    assert await transport.is_alive(JOB_ID, str(workdir)) is True


@pytest.mark.parametrize("variant", ["/hub/p/", "/hub//p", "/hub/./p"])
async def test_mirror_normalizes_the_workdir_first(
    make_transport: Callable[..., SlurmSshTransport], variant: str
) -> None:
    transport = make_transport()

    assert await transport.mirror(variant) == await transport.mirror("/hub/p")


@pytest.mark.parametrize(
    "path",
    [
        "/hub/project/../../etc/passwd",
        "/hub/project/x.pypsa-app/runs",
        "~2/file",
    ],
)
async def test_target_path_refuses_escapes_and_lookalikes(
    make_transport: Callable[..., SlurmSshTransport],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    transport = make_transport(remote_root="~/remote")

    with pytest.raises(TransportError, match="path outside the remote root"):
        await transport.target_path(path)


async def test_target_path_refuses_a_sibling_sharing_the_roots_prefix(
    make_transport: Callable[..., SlurmSshTransport], remote_root: Path
) -> None:
    transport = make_transport()

    with pytest.raises(TransportError, match="path outside the remote root"):
        await transport.target_path(f"{remote_root}2/file")
