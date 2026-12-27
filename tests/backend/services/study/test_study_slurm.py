"""A study run end to end on `slurm-ssh` over the fake ssh, rsync and slurm shims.
Submit, stage, launch, deliver the proposal over ssh and settle, no Docker."""

from __future__ import annotations

import asyncio
import os
import shlex
import shutil
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
import yaml
from sqlalchemy import select

from pypsa_app.backend.models import AgentSession, RunStatus, StudyRun, User
from pypsa_app.backend.services.projects.publish import publish_project
from pypsa_app.backend.services.study.submit import submit_bundle
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.paths import (
    create_session_dir,
    project_dir,
    run_config_path,
)
from tests.support.git import git
from tests.support.jobs import drain_jobs, terminal_run
from tests.support.knowledge import FIXTURE_TREE
from tests.support.pixi import write_fake_pixi
from tests.support.slurm_shim import write_slurm_profile, write_slurm_shims
from tests.support.study import (
    GOOD_SPECS,
    add_backend,
    bundle_doc,
    local_git_repo,
    registered_project,
    settle_all,
    study_for,
)
from tests.support.users import editor_access

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

pytestmark = pytest.mark.skipif(
    shutil.which("rsync") is None, reason="rsync is not installed"
)


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    """Local mode, so outputs come home over the ssh courier, not the bucket."""
    return {
        "mode": "local",
        "app": {"knowledge_dir": str(FIXTURE_TREE), "default_model": "alpha"},
    }


@pytest.fixture
def cluster(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The shimmed cluster, registered in the backends file. Returns its remote root."""
    shim_dir = write_slurm_shims(tmp_path / "shims")
    monkeypatch.setenv("PATH", f"{shim_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    write_slurm_profile(tmp_path / "xdg")
    (tmp_path / "id_ed25519").touch()
    (tmp_path / "known_hosts").touch()
    remote = tmp_path / "remote"
    settings.backends_file_path.write_text(
        yaml.safe_dump(
            {
                "backends": [
                    {
                        "name": "cluster",
                        "type": "slurm-ssh",
                        "host": "cluster",
                        "user": "u",
                        "key_path": str(tmp_path / "id_ed25519"),
                        "known_hosts": str(tmp_path / "known_hosts"),
                        "remote_root": str(remote),
                    }
                ]
            }
        )
    )
    return remote


def _snapshot_python(directory: Path) -> Path:
    """The cluster env's Python, running the real site step for the ssh courier."""
    plugin = Path(__file__).resolve().parents[4] / "src" / "runner" / "plugin"
    script = directory / "snapshot-python"
    script.write_text(
        "#!/bin/bash\n"
        f'export PYTHONPATH="{plugin}${{PYTHONPATH:+:$PYTHONPATH}}"\n'
        f'exec {shlex.quote(sys.executable)} "$@"\n'
    )
    script.chmod(0o755)
    return script


async def _run_study(
    db: Session, tmp_path: Path, remote: Path, *, layout: str | None
) -> tuple[Path, Path, StudyRun, list[str]]:
    """Submit the bundle on the cluster and drain the run and settle jobs.

    Returns the hub workdir, the argv log, the settled row and the verify paths.
    """
    user = db.scalar(select(User).where(User.username == "system"))
    repo = local_git_repo(tmp_path)
    (repo / "pixi.lock").write_text("version: 6\n")
    git("add", "-A", cwd=repo)
    git("commit", "-m", "lock", cwd=repo)
    if layout is not None:
        (repo / "workdir-layout.yaml").write_text(layout)
    project = registered_project(db, user, repo)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    # Session creation stamps the workdir, which the ssh courier reads.
    create_session_dir(project, session.id)
    study = settle_all(db, study_for(db, session), GOOD_SPECS)
    study.bundle = bundle_doc()
    db.commit()

    submitted = await submit_bundle(
        db,
        editor_access(project, user),
        session,
        backend=add_backend(db, "cluster", kind="slurm-ssh").name,
        require_review=False,
    )
    verify = [network.path for network in submitted.spec.verify]
    assert verify
    # What the run job's `entry` does before launch; `terminal_run` skips it.
    publish_project(project.id)

    pixi_dir = remote / ".pixi" / "bin"
    pixi_dir.mkdir(parents=True)
    argv_log = tmp_path / "argv.log"
    write_fake_pixi(
        pixi_dir,
        argv_log=argv_log,
        writes=dict.fromkeys(verify, "network"),
        snapshot_python=str(_snapshot_python(tmp_path)),
    )

    # The run job opens its own event loop, so it drains off this one.
    run = await asyncio.to_thread(terminal_run, submitted.run.id)
    assert run.status is RunStatus.COMPLETED
    await asyncio.to_thread(drain_jobs, kinds=("settle",))
    db.expire_all()
    row = db.get(StudyRun, submitted.run.id)
    assert row is not None
    return project_dir(project), argv_log, row, verify


def _assert_shipped_and_run(
    workdir: Path, remote: Path, argv_log: Path, config: str
) -> None:
    [shipped] = remote.glob(f"**/{config}")
    # Each snakemake call (unlock included) logs its argv, then a
    # `SNAKEMAKE_OUTPUT_CACHE=` line; split on that line into invocations.
    invocations: list[list[str]] = [[]]
    for line in argv_log.read_text().splitlines():
        invocations[-1].append(line)
        if line.startswith("SNAKEMAKE_OUTPUT_CACHE="):
            invocations.append([])
    [argv] = [
        call
        for call in invocations
        if "--configfile" in call and "--unlock" not in call
    ]
    flag = argv.index("--configfile")
    assert argv[flag + 1] == config
    assert shipped.read_text() == (workdir / config).read_text()


async def test_a_study_run_on_slurm_reads_its_run_folder_and_settles_pass(
    db: Session, tmp_path: Path, cluster: Path
) -> None:
    workdir, argv_log, row, verify = await _run_study(
        db, tmp_path, cluster, layout=None
    )

    _assert_shipped_and_run(workdir, cluster, argv_log, run_config_path(row.run_id))
    assert all((workdir / path).is_file() for path in verify)
    assert row.verdict == "pass"
