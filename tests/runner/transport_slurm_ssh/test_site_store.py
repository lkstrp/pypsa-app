"""A run with a `site_store` over the fake login node and a real local store API."""

from __future__ import annotations

import shutil
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from runner import _control as control
from runner._backend import ShellBackend
from runner._config import RunnerConfig
from runner._models import JobCreate, SiteStore
from runner.plugin.pypsa_app_snapshot import HttpStore, Producer, publish
from tests.runner.transport_slurm_ssh.helpers import JOB_ID, _rctl
from tests.support.fakes.storestate import RefusableApi, launcher, load, save
from tests.support.git import git
from tests.support.pixi import write_fake_pixi
from tests.support.runner import wait_for_state

if TYPE_CHECKING:
    from collections.abc import Callable

    from runner._transports.slurm_ssh import SlurmSshTransport

pytestmark = pytest.mark.skipif(
    shutil.which("rsync") is None, reason="rsync is not installed"
)

TOKEN = "run-token"
PROJECT = "11111111-1111-1111-1111-111111111111"


@pytest.fixture
def state(tmp_path: Path) -> Path:
    return tmp_path / "store-state.pickle"


@pytest.fixture
def api(state: Path, monkeypatch: pytest.MonkeyPatch) -> RefusableApi:
    """The fake store, in this process and, through `state`, in the run's."""
    fake = load(state)
    monkeypatch.setattr(urllib.request, "_opener", None)
    urllib.request.install_opener(urllib.request.build_opener(fake))
    save(fake, state)
    return fake


def _seed(src: Path, api: RefusableApi, state: Path, tmp_path: Path) -> None:
    """Publish `src` as the project's version 1."""
    publish(
        src,
        tmp_path / "srctier",
        HttpStore(api.host, TOKEN, PROJECT),
        base=None,
        producer=Producer("write"),
    )
    save(api, state)


@pytest.fixture
def seeded(api: RefusableApi, state: Path, tmp_path: Path) -> Path:
    """The project's version 1 holds `a.txt`, the state file is where it lives."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.txt").write_bytes(b"alpha")
    _seed(src, api, state, tmp_path)
    return state


@pytest.fixture
def shell(
    make_transport: Callable[..., SlurmSshTransport],
    remote_root: Path,
    state: Path,
    tmp_path: Path,
) -> ShellBackend:
    pixi_dir = remote_root / ".pixi" / "bin"
    pixi_dir.mkdir(parents=True)
    write_fake_pixi(
        pixi_dir,
        snapshot_python=str(launcher(tmp_path, state)),
        writes={"results/out.txt": "made on the cluster"},
    )
    config = RunnerConfig(
        local_runtime="slurm",
        pixi_path=str(pixi_dir / "pixi"),
        site_tier=str(remote_root / ".cache"),
        launch_timeout=10.0,
    )
    return ShellBackend(make_transport(), config)


def _spec(workdir: Path, api: RefusableApi) -> JobCreate:
    return JobCreate(
        workdir_path=str(workdir),
        store_host=api.host,
        store_token=TOKEN,
        site_store=SiteStore(project_id=PROJECT),
    )


async def _mirror_ctl(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path
) -> tuple[Path, Path]:
    mirror = await make_transport().mirror()
    return Path(mirror), _rctl(mirror)


async def _run(shell: ShellBackend, workdir: Path, api: RefusableApi) -> None:
    await shell.create(JOB_ID, _spec(workdir, api))
    await wait_for_state(shell, JOB_ID, str(workdir), "exited", timeout=60.0)


async def test_the_run_materialises_before_snakemake_and_delivers_after_it(
    shell: ShellBackend,
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    api: RefusableApi,
    seeded: Path,
) -> None:
    await _run(shell, workdir, api)

    mirror, ctl = await _mirror_ctl(make_transport, workdir)
    assert (mirror / "a.txt").read_bytes() == b"alpha"
    assert (mirror / "results" / "out.txt").read_text() == "made on the cluster"
    assert (ctl / control.EXIT_FILE).read_text().strip() == "0"
    assert (ctl / control.DELIVERED_FILE).exists()
    assert not (ctl / control.PROPOSAL_FILE).exists()
    assert (ctl / control.SNAPSHOT_DIR / "pypsa_app_snapshot" / "_site.py").is_file()
    assert not (mirror / "Snakefile").exists()

    hub = load(seeded)
    # The first post is the seed's, the run's is the only one after it.
    (proposal,) = hub.snapshot_posts[1:]
    assert proposal["base_version"] == 1
    assert {f["path"] for f in proposal["files"]} >= {"a.txt", "results/out.txt"}
    assert len(hub.snapshots[PROJECT]) == 2


async def test_a_failing_hub_leaves_the_proposal_pending_until_it_recovers(
    shell: ShellBackend,
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    api: RefusableApi,
    seeded: Path,
) -> None:
    transport = make_transport()
    hub = load(seeded)
    hub.refuse = True
    save(hub, seeded)
    await _run(shell, workdir, api)

    _, ctl = await _mirror_ctl(make_transport, workdir)
    assert (ctl / control.PROPOSAL_FILE).exists()
    assert not (ctl / control.DELIVERED_FILE).exists()
    assert await transport.deliver_results(JOB_ID, str(workdir)) == "pending"

    hub = load(seeded)
    hub.refuse = False
    save(hub, seeded)
    assert await transport.deliver_results(JOB_ID, str(workdir)) == "delivered"
    assert (ctl / control.DELIVERED_FILE).exists()
    assert len(load(seeded).snapshots[PROJECT]) == 2
    assert await transport.deliver_results(JOB_ID, str(workdir)) == "delivered"


async def test_only_a_late_delivery_gives_the_script_a_longer_limit(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path
) -> None:
    transport = make_transport()
    _, ctl = await _mirror_ctl(make_transport, workdir)
    ctl.mkdir(parents=True)
    (ctl / control.PROPOSAL_SCRIPT).write_text(
        'echo "${1:-own}" >> "$(dirname "$0")/limits"\n'
    )

    assert await transport.deliver_results(JOB_ID, str(workdir)) == "pending"
    assert await transport.deliver_results(JOB_ID, str(workdir), late=True) == "pending"

    assert (ctl / "limits").read_text().split() == ["own", "3300"]


async def test_a_hub_that_cannot_materialise_fails_the_run_with_its_reason(
    shell: ShellBackend,
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    api: RefusableApi,
    state: Path,
) -> None:
    api.fail = 500
    save(api, state)
    await _run(shell, workdir, api)

    _, ctl = await _mirror_ctl(make_transport, workdir)
    assert "materialising" in (ctl / control.REASON_FILE).read_text()
    assert (ctl / control.EXIT_FILE).read_text().strip() == "1"
    assert await make_transport().deliver_results(JOB_ID, str(workdir)) == "none"


async def test_stage_with_a_site_store_makes_the_directories_and_pushes_nothing(
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    api: RefusableApi,
) -> None:
    await make_transport().stage(JOB_ID, str(workdir), _spec(workdir, api))

    mirror, ctl = await _mirror_ctl(make_transport, workdir)
    assert ctl.is_dir()
    assert not (mirror / "Snakefile").exists()
    assert not (mirror / "Snakefile").exists()


async def test_a_run_records_the_handed_commit_without_a_checkout(
    shell: ShellBackend,
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    api: RefusableApi,
    state: Path,
    tmp_path: Path,
) -> None:
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.txt").write_bytes(b"alpha")
    git("init", "-b", "main", cwd=src)
    git("add", "a.txt", cwd=src)
    git("commit", "-m", "init", cwd=src)
    _seed(src, api, state, tmp_path)
    assert api.snapshots[PROJECT][0]["bundle_hash"] is not None
    spec = _spec(workdir, api).model_copy(update={"git_sha": "deadbeef"})
    await shell.create(JOB_ID, spec)
    await wait_for_state(shell, JOB_ID, str(workdir), "exited", timeout=60.0)

    status = await shell.status(JOB_ID, str(workdir))
    assert status.git_sha == "deadbeef"
    mirror, _ = await _mirror_ctl(make_transport, workdir)
    assert (mirror / "a.txt").read_bytes() == b"alpha"
    assert not (mirror / ".git").exists()
