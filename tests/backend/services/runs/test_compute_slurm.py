"""The app side of the `slurm-ssh` backend: its construction and error mapping."""

from __future__ import annotations

import os
import shutil
import tempfile
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend import process_state
from pypsa_app.backend.errors import UnavailableError, UnprocessableError
from pypsa_app.backend.models import ComputeBackendRow
from pypsa_app.backend.services.runs import compute
from pypsa_app.backend.services.runs.compute import slurm_transport
from pypsa_app.backend.services.runs.compute.adapter import (
    ComputeAdapter,
    slurm_backend,
)
from pypsa_app.backend.services.runs.compute.kinds.slurm_ssh import SlurmSshBackendSpec
from pypsa_app.backend.services.runs.compute.resolve import compute_backend_for
from pypsa_app.backend.services.runs.transfer import site_transfer
from pypsa_app.backend.settings import settings
from runner import _control as control
from runner._backend import ShellBackend
from runner._models import JobCreate, SiteStore
from runner._rsync_transfer import RsyncTransfer
from runner._transfer import BucketTransfer
from runner._transports.slurm_envs import RemoteEnvStore
from runner._transports.slurm_ssh import (
    REASON_PROFILE_MISSING,
    SlurmSshTransport,
)
from tests.support.git import git
from tests.support.pixi import write_fake_pixi
from tests.support.runner import SLURM_PROJECT, build_slurm_transport
from tests.support.settings import settings_override
from tests.support.slurm_shim import write_slurm_profile, write_slurm_shims

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

pytestmark = pytest.mark.skipif(
    shutil.which("rsync") is None, reason="rsync is not installed"
)

JOB_ID = "job-1"


def _job(workdir: Path) -> JobCreate:
    """A site-store job: the mirror holds no checkout, the cluster materialises it."""
    return JobCreate(
        workdir_path=str(workdir), site_store=SiteStore(project_id="project")
    )


def _init_git_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    git("init", cwd=path)
    (path / "Snakefile").write_text("rule all:\n    shell: 'true'\n")
    (path / "pixi.lock").write_text("version: 6\n")
    git("add", "-A", cwd=path)
    git("commit", "-m", "initial", cwd=path)


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    wd = tmp_path / "workdir"
    _init_git_repo(wd)
    return wd


@pytest.fixture
def shim_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = write_slurm_shims(tmp_path / "shims")
    monkeypatch.setenv("PATH", f"{directory}:{os.environ['PATH']}")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    write_slurm_profile(tmp_path / "xdg")
    # These jobs name a store the cluster reads itself, which is server mode.
    settings_override(mode="server")
    return directory


def _spec(tmp_path: Path, **overrides: object) -> SlurmSshBackendSpec:
    key_path = tmp_path / "id_ed25519"
    known_hosts = tmp_path / "known_hosts"
    key_path.touch(exist_ok=True)
    known_hosts.touch(exist_ok=True)
    fields: dict[str, object] = {
        "name": "cluster",
        "type": "slurm-ssh",
        "host": "cluster",
        "user": "u",
        "key_path": str(key_path),
        "known_hosts": str(known_hosts),
        "remote_root": str(tmp_path / "remote"),
    }
    fields.update(overrides)
    return SlurmSshBackendSpec.model_validate(fields)


def _fake_pixi(tmp_path: Path) -> None:
    pixi_dir = tmp_path / "remote" / ".pixi" / "bin"
    pixi_dir.mkdir(parents=True, exist_ok=True)
    write_fake_pixi(pixi_dir, sleep=0.1)


# --- construction ------------------------------------------------------------


def test_compute_backend_for_builds_the_adapter_over_the_slurm_transport(
    engine_db: Session,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    settings.backends_file_path.write_text("""\
backends:
  - name: cluster
    type: slurm-ssh
    host: cluster.invalid
    remote_root: /scratch/pypsa-app
    profile: fast
    snakemake_args: ["--jobs", "7"]
""")
    row = ComputeBackendRow(name="cluster", type="slurm-ssh", is_active=True)

    backend = compute_backend_for(row, uuid.uuid4())

    assert isinstance(backend, ComputeAdapter)
    shell = backend._shell
    assert isinstance(shell, ShellBackend)
    assert isinstance(backend._mirror, SlurmSshTransport)
    config = shell._config
    assert config.local_runtime == "slurm"
    assert config.default_snakemake_args[:2] == ["--profile", "fast"]
    assert config.default_snakemake_args[2:] == ["--jobs", "7"]
    assert config.pixi_path == "/scratch/pypsa-app/.pixi/bin/pixi"
    assert config.site_tier == "/scratch/pypsa-app/.cache"


def test_the_control_dir_sits_under_ssh_control_root_not_the_data_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))

    transport = slurm_transport(_spec(tmp_path), SLURM_PROJECT)

    control_dir = transport._session._control_dir
    assert control_dir == tmp_path / f"pypsa-app-ssh-{os.getuid()}"
    assert not str(control_dir).startswith(str(settings.data_dir_path))


def test_slurm_transport_maps_a_refused_control_root_to_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    (tmp_path / f"pypsa-app-ssh-{os.getuid()}").write_text("planted")

    with pytest.raises(UnavailableError, match="refusing ssh control root"):
        slurm_transport(_spec(tmp_path), SLURM_PROJECT)


def test_the_spec_reaches_the_ssh_target_and_the_transport(tmp_path: Path) -> None:
    spec = _spec(
        tmp_path, pixi_cache_dir="/scratch/pixi-cache", snakemake_args=["--cores", "2"]
    )

    transport = slurm_transport(spec, SLURM_PROJECT)
    backend = slurm_backend(transport, spec, "slurm")

    target = transport._session.target
    assert target.user == "u"
    assert target.key_path == str(tmp_path / "id_ed25519")
    assert target.known_hosts == str(tmp_path / "known_hosts")
    assert backend._shell._envs._pixi_cache_dir == "/scratch/pixi-cache"
    config = backend._shell._config
    assert config.default_snakemake_args == ["--profile", "slurm", "--cores", "2"]
    assert config.pixi_path == f"{tmp_path}/remote/.pixi/bin/pixi"


async def test_the_slurm_backend_installs_with_the_specs_site_tier(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, built = build_slurm_transport(tmp_path, monkeypatch)
    cache = tmp_path / "pixi-cache"
    spec = built.model_copy(update={"pixi_cache_dir": str(cache)})
    backend = slurm_backend(slurm_transport(spec, SLURM_PROJECT), spec, "slurm")
    pixi_dir = tmp_path / "remote" / ".pixi" / "bin"
    pixi_dir.mkdir(parents=True)
    write_fake_pixi(pixi_dir)
    workdir = tmp_path / "workdir"
    _init_git_repo(workdir)

    await backend.ensure_env(str(workdir))

    assert isinstance(backend._shell._envs, RemoteEnvStore)
    calls = (tmp_path / "shims" / "calls.log").read_text().splitlines()
    (srun,) = [line for line in calls if line.startswith("srun ")]
    assert f"PIXI_CACHE_DIR={cache}" in srun


def test_server_settings_move_files_through_the_bucket() -> None:
    settings_override(mode="server")

    assert isinstance(site_transfer(), BucketTransfer)


def test_the_transfer_is_chosen_once_until_process_state_is_reset() -> None:
    first = site_transfer()
    settings_override(mode="server")

    assert isinstance(first, RsyncTransfer)
    assert site_transfer() is first

    process_state.reset()
    settings_override(mode="server")
    assert isinstance(site_transfer(), BucketTransfer)


def test_compute_reexports_the_transports_profile_error() -> None:
    from runner._transports.slurm_ssh import ProfileError

    assert compute.ProfileError is ProfileError


# --- behavior through the shim ----------------------------------------------


async def test_create_on_the_slurm_backend_probes_the_profile_and_pixi_once(
    tmp_path: Path, shim_dir: Path, workdir: Path
) -> None:
    _fake_pixi(tmp_path)
    spec = _spec(tmp_path)
    backend = slurm_backend(slurm_transport(spec, SLURM_PROJECT), spec, "slurm")

    await backend.create(JOB_ID, _job(workdir))
    await backend.cancel(JOB_ID, str(workdir))

    calls = (shim_dir / "calls.log").read_text().splitlines()
    ssh = [line for line in calls if line.startswith("ssh ")]
    assert len([line for line in ssh if "snakemake/" in line]) == 1
    assert len([line for line in ssh if line.startswith("ssh PIXI=")]) == 1


async def test_env_without_a_profile_refuses_422_and_pushes_nothing(
    tmp_path: Path,
    shim_dir: Path,
    workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "empty-xdg"))
    if Path("/etc/xdg/snakemake/slurm/config.yaml").exists():  # noqa: ASYNC240 one stat
        pytest.skip("host carries /etc/xdg/snakemake/slurm")
    _fake_pixi(tmp_path)
    spec = _spec(tmp_path)
    transport = slurm_transport(spec, SLURM_PROJECT)
    backend = slurm_backend(transport, spec, "slurm")
    (workdir / "pixi.lock").write_text("version: 6\n")

    # The worker's launch prepares the env before `create` stages anything.
    with pytest.raises(UnprocessableError) as exc:
        await backend.ensure_env(str(workdir))

    assert exc.value.detail == REASON_PROFILE_MISSING.format(
        name="slurm", host="cluster"
    )
    mirror = Path(await transport.mirror())
    assert not (mirror / "Snakefile").exists()
    assert not (mirror / control.APP_DIR).exists()


async def test_mirror_verbs_map_an_ssh_failure_to_unavailable(
    tmp_path: Path, shim_dir: Path, workdir: Path
) -> None:
    spec = _spec(tmp_path)
    backend = slurm_backend(slurm_transport(spec, SLURM_PROJECT), spec, "slurm")
    (shim_dir / "ssh").write_text(
        "#!/bin/sh\necho 'Connection reset by peer' >&2\nexit 255\n"
    )

    with pytest.raises(UnavailableError, match="Connection reset"):
        await backend.read_workdir_tail(str(workdir), "logs/x.log", 100)


async def test_an_unreachable_hosts_health_is_degraded_not_raised(
    tmp_path: Path, shim_dir: Path
) -> None:
    (shim_dir / "ssh").write_text("#!/bin/sh\necho 'no route to host' >&2\nexit 255\n")
    spec = _spec(tmp_path)

    health = await slurm_backend(
        slurm_transport(spec, SLURM_PROJECT), spec, "slurm"
    ).health()

    assert health.status == "degraded"
    assert health.transport is False
    assert health.detail


async def test_health_is_ok_over_the_shim(tmp_path: Path, shim_dir: Path) -> None:
    spec = _spec(tmp_path)

    health = await slurm_backend(
        slurm_transport(spec, SLURM_PROJECT), spec, "slurm"
    ).health()

    assert health.status == "ok"
    assert health.runtime == "slurm"
