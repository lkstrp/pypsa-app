"""`build_job_surface` and `open_slurm_site`, the run path's one factory."""

from __future__ import annotations

import os
import tempfile
from typing import TYPE_CHECKING

import pytest

from runner import (
    BucketTransfer,
    LocalSpec,
    SlurmSpec,
    TransportError,
    build_job_surface,
    open_slurm_site,
)
from runner._backend import ShellBackend
from runner._config import DEFAULT_SNAKEMAKE_ARGS, RunnerConfig
from runner.pixi import PixiLayout

if TYPE_CHECKING:
    from pathlib import Path

    from runner import SiteTransfer


def _site(
    tmp_path: Path,
    transfer: SiteTransfer | None = None,
    project: str | None = None,
):
    return open_slurm_site(
        name="cluster",
        host="cluster.invalid",
        user=None,
        key_path=None,
        known_hosts=None,
        remote_root="/scratch/app",
        profile="fast",
        transfer=transfer or BucketTransfer(),
        project=project,
    )


def test_local_spec_builds_the_unsafe_process_config(tmp_path: Path) -> None:
    pixi = PixiLayout.from_root(str(tmp_path / "pixi"))
    spec = LocalSpec(pixi_path="/usr/bin/pixi", site_tier="/t/tier", pixi=pixi)

    surface = build_job_surface(spec)

    assert isinstance(surface, ShellBackend)
    assert surface._config == RunnerConfig(
        local_runtime="unsafe-process",
        pixi_path="/usr/bin/pixi",
        default_snakemake_args=DEFAULT_SNAKEMAKE_ARGS,
        site_tier="/t/tier",
        pixi=pixi,
    )


def test_slurm_spec_names_the_profile_first_under_the_remote_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    transport = _site(tmp_path)
    spec = SlurmSpec(
        transport=transport,
        remote_root="/scratch/app",
        profile="fast",
        snakemake_args=("--cores", "2"),
    )

    surface = build_job_surface(spec)

    assert isinstance(surface, ShellBackend)
    config = surface._config
    assert config.local_runtime == "slurm"
    assert config.default_snakemake_args == ["--profile", "fast", "--cores", "2"]
    assert config.pixi_path == "/scratch/app/.pixi/bin/pixi"
    assert config.site_tier == "/scratch/app/.cache"


def test_open_slurm_site_passes_a_refused_control_root_through(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    (tmp_path / f"pypsa-app-ssh-{os.getuid()}").write_text("planted")

    with pytest.raises(TransportError, match="refusing"):
        _site(tmp_path)


async def test_open_slurm_site_binds_the_transport_to_the_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    project = "0f8fad5b-d9cb-469f-a165-70867728950e"

    bound, unbound = _site(tmp_path, project=project), _site(tmp_path)

    assert await bound.mirror() == f"/scratch/app/{project}"
    with pytest.raises(TransportError, match="no project"):
        await unbound.mirror()
