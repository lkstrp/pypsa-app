"""Fixtures shared by the slurm-ssh transport tests."""

from __future__ import annotations

import os
import subprocess
from typing import TYPE_CHECKING

import pytest

from runner._transfer import BucketTransfer
from runner._transports.slurm_envs import RemoteEnvStore
from runner._transports.slurm_ssh import (
    SlurmSshTransport,
)
from runner._transports.ssh import SshSession, SshTarget
from tests.support.git import git
from tests.support.slurm_shim import write_slurm_profile, write_slurm_shims

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


from tests.runner.transport_slurm_ssh.helpers import PROJECT, EnvRig


@pytest.fixture
def shim_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = write_slurm_shims(tmp_path / "shims")
    monkeypatch.setenv("PATH", f"{directory}:{os.environ['PATH']}")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    return directory


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    wd = tmp_path / "workdir"
    wd.mkdir()
    git("init", cwd=wd)
    (wd / "Snakefile").write_text("rule all:\n    shell: 'true'\n")
    (wd / "pixi.lock").write_text("version: 6\n")
    git("add", "-A", cwd=wd)
    git("commit", "-m", "initial", cwd=wd)
    return wd


@pytest.fixture
def remote_root(tmp_path: Path) -> Path:
    root = tmp_path / "remote"
    root.mkdir()
    return root


@pytest.fixture
def make_transport(
    tmp_path: Path, shim_dir: Path, remote_root: Path
) -> Callable[..., SlurmSshTransport]:
    def _make(**overrides: object) -> SlurmSshTransport:
        target = overrides.pop("target", None) or SshTarget(
            name="cluster", host="cluster", user="u"
        )
        session = SshSession(target, tmp_path / "ssh")
        kwargs: dict[str, object] = {
            "remote_root": str(remote_root),
            "profile": "slurm",
            "transfer": BucketTransfer(),
            "project": PROJECT,
        }
        kwargs.update(overrides)
        return SlurmSshTransport(session, **kwargs)

    return _make


_STORE_KNOBS = ("pixi_cache_dir", "install_timeout", "pixi_version", "release_base")


@pytest.fixture
def make_envs(
    make_transport: Callable[..., SlurmSshTransport],
) -> Callable[..., RemoteEnvStore]:
    """A `RemoteEnvStore` over `make_transport`, the store's knobs split off."""

    def _make(**overrides: object) -> RemoteEnvStore:
        knobs = {k: overrides.pop(k) for k in _STORE_KNOBS if k in overrides}
        return RemoteEnvStore(make_transport(**overrides), **knobs)

    return _make


@pytest.fixture
def live_group() -> subprocess.Popen[bytes]:
    proc = subprocess.Popen(["sleep", "30"], start_new_session=True)
    yield proc
    proc.kill()
    proc.wait()


@pytest.fixture
def rig(tmp_path: Path, remote_root: Path, workdir: Path, xdg_profile: None) -> EnvRig:
    return EnvRig(tmp_path, remote_root, workdir)


@pytest.fixture
def xdg_profile(tmp_path: Path, shim_dir: Path) -> None:
    write_slurm_profile(tmp_path / "xdg", partition="std", account="acct")
