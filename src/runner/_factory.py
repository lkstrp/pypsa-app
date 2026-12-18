"""One factory building a `JobSurface` from a local or slurm spec."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from runner._backend import ShellBackend, build_backend
from runner._config import DEFAULT_SNAKEMAKE_ARGS, RunnerConfig
from runner._transports.slurm_envs import RemoteEnvStore
from runner._transports.slurm_ssh import SlurmSshTransport
from runner._transports.ssh import SshSession, SshTarget, ssh_control_root

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from runner._local import LocalExec
    from runner._models import Runtime
    from runner._protocols import JobSurface
    from runner.pixi import PixiLayout

__all__ = ["LocalSpec", "SlurmSpec", "build_job_surface", "open_slurm_site"]


@dataclass(frozen=True, slots=True)
class LocalSpec:
    """An in-process `unsafe-process` backend."""

    pixi_path: str
    site_tier: str
    pixi: PixiLayout
    local: LocalExec | None = None
    runtime: Runtime = "unsafe-process"


@dataclass(frozen=True, slots=True)
class SlurmSpec:
    """A shell backend over a `SlurmSshTransport`, its state under `remote_root`."""

    transport: SlurmSshTransport
    remote_root: str
    profile: str
    snakemake_args: tuple[str, ...] = ()
    pixi_cache_dir: str | None = None
    runtime: Runtime = "slurm"


def build_job_surface(spec: LocalSpec | SlurmSpec) -> JobSurface:
    """Return the `JobSurface` for `spec`."""
    if isinstance(spec, LocalSpec):
        config = RunnerConfig(
            local_runtime=spec.runtime,
            pixi_path=spec.pixi_path,
            # Client args come after these, so an explicit --cores wins.
            default_snakemake_args=DEFAULT_SNAKEMAKE_ARGS,
            site_tier=spec.site_tier,
            pixi=spec.pixi,
        )
        return build_backend(config, local=spec.local)
    config = RunnerConfig(
        local_runtime=spec.runtime,
        pixi_path=f"{spec.remote_root}/.pixi/bin/pixi",
        site_tier=f"{spec.remote_root}/.cache",
        # Client args come after these, so an explicit --cores wins.
        default_snakemake_args=["--profile", spec.profile, *spec.snakemake_args],
    )
    envs = RemoteEnvStore(spec.transport, pixi_cache_dir=spec.pixi_cache_dir)
    return ShellBackend(spec.transport, config, envs=envs)


def open_slurm_site(  # noqa: PLR0913 every knob is a distinct deployment setting
    *,
    name: str,
    host: str,
    user: str | None,
    key_path: str | None,
    known_hosts: str | None,
    remote_root: str,
    profile: str,
    roots: Callable[[str], tuple[str, ...]] | None,
    hub_tier: Path | None,
    site_tier: str | None,
    current_rows: Callable[[str], bytes | None] | None,
) -> SlurmSshTransport:
    """Return a `SlurmSshTransport` over a fresh `SshSession`."""
    target = SshTarget(
        name=name, host=host, user=user, key_path=key_path, known_hosts=known_hosts
    )
    control_root = ssh_control_root()
    return SlurmSshTransport(
        SshSession(target, control_root),
        remote_root=remote_root,
        profile=profile,
        roots=roots,
        hub_tier=hub_tier,
        site_tier=site_tier,
        current_rows=current_rows,
    )
