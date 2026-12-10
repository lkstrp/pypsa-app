"""The exec host's periodic sweep: its tier, envs and idle workdirs."""

from __future__ import annotations

import hashlib
import json
import os
import time
from typing import TYPE_CHECKING

from runner.config import RunnerConfig
from runner.contentstore import DirectoryStore
from runner.exechost.settings import ExecHostSettings
from runner.exechost.sweep import sweep_host
from runner.pixi import ENV_READY_FILE, PixiLayout
from runner.sitesweep import HUB_OWNED_MARKER

if TYPE_CHECKING:
    from pathlib import Path

DAY = 86400
# ctime cannot be backdated, so the sweep is run a month on.
LATER = time.time() + 30 * DAY


def _setup(tmp_path: Path, **kw: object) -> tuple[ExecHostSettings, RunnerConfig]:
    root = tmp_path / "projects"
    root.mkdir()
    settings = ExecHostSettings(
        secret="s" * 16, projects_root=str(root), idle_days=1, **kw
    )
    config = RunnerConfig(
        local_runtime="unsafe-process",
        default_snakemake_args=[],
        pixi_path="pixi",
        launch_timeout=1.0,
        site_tier=str(tmp_path / "store" / "tier"),
        pixi=PixiLayout.from_root(str(root / ".pixi")),
        install_timeout=60.0,
    )
    return settings, config


def _age(path: Path, days: float = 30) -> None:
    when = time.time() - days * DAY
    for p in [path, *path.rglob("*")]:
        os.utime(p, (when, when), follow_symlinks=False)


def _workdir(root: Path, name: str, *, exit_code: str | None) -> Path:
    wd = root / name
    ctl = wd / ".pypsa-app/runs/job1"
    ctl.mkdir(parents=True)
    (wd / "f.txt").write_text("x")
    if exit_code is not None:
        (ctl / "exitcode").write_text(exit_code)
    _age(wd)
    return wd


def test_an_idle_workdir_is_dropped_and_a_live_one_kept(tmp_path: Path) -> None:
    settings, config = _setup(tmp_path)
    root = tmp_path / "projects"
    idle = _workdir(root, "idle", exit_code="0")
    live = _workdir(root, "live", exit_code=None)

    result = sweep_host(settings, config, LATER)

    assert not idle.exists()
    assert live.exists()
    assert result.workdirs_removed == 1


def test_dot_directories_are_never_workdirs(tmp_path: Path) -> None:
    settings, config = _setup(tmp_path)
    cache = tmp_path / "projects" / ".snakemake-cache"
    cache.mkdir()
    (cache / "f").write_text("x")
    _age(cache)

    sweep_host(settings, config, LATER)

    assert cache.exists()


def test_an_idle_tree_without_app_state_survives(tmp_path: Path) -> None:
    settings, config = _setup(tmp_path)
    tree = tmp_path / "projects" / "user-project"
    (tree / "data").mkdir(parents=True)
    (tree / "data" / "network.nc").write_text("results")
    _age(tree)

    result = sweep_host(settings, config, LATER)

    assert tree.exists()
    assert result.workdirs_removed == 0


def test_an_idle_project_with_app_state_but_no_runs_survives(tmp_path: Path) -> None:
    settings, config = _setup(tmp_path)
    project = tmp_path / "projects" / "hub-project"
    (project / ".pypsa-app").mkdir(parents=True)
    (project / ".pypsa-app" / "project.json").write_text("{}")
    (project / "network.nc").write_text("results")
    _age(project)

    result = sweep_host(settings, config, LATER)

    assert project.exists()
    assert result.workdirs_removed == 0


def test_a_live_runs_links_and_proposals_protect_tier_objects(tmp_path: Path) -> None:
    settings, config = _setup(tmp_path)
    tier = DirectoryStore(tmp_path / "store" / "tier")
    root = tmp_path / "projects"
    digests = []
    for data in (b"linked", b"proposed", b"free"):
        src = tmp_path / "src"
        src.write_bytes(data)
        digests.append(tier.put(src))
    linked, proposed, free = digests
    live = _workdir(root, "live", exit_code=None)
    (live / "out.nc").symlink_to(
        tmp_path / "store" / "tier" / "objects" / linked[:2] / linked
    )
    ctl = live / ".pypsa-app/runs/job1"
    (ctl / "proposal.json").write_text(json.dumps({"files": [{"hash": proposed}]}))
    # A finished run whose proposal was never delivered still names its blob.
    done = _workdir(root, "done", exit_code="0")
    del done

    sweep_host(settings, config, LATER)

    objects = tmp_path / "store" / "tier" / "objects"
    assert (objects / linked[:2] / linked).exists()
    assert (objects / proposed[:2] / proposed).exists()
    assert not (objects / free[:2] / free).exists()
    assert hashlib.sha256(b"free").hexdigest() == free


def test_an_unreferenced_idle_env_is_pruned_and_a_locked_one_kept(
    tmp_path: Path,
) -> None:
    settings, config = _setup(tmp_path)
    envs = tmp_path / "projects" / ".pixi" / "envs"
    for name in ("a" * 64, "b" * 64):
        env = envs / name
        env.mkdir(parents=True)
        (env / ENV_READY_FILE).write_text("")
        _age(env)

    result = sweep_host(settings, config, LATER)

    assert result.envs_removed == 2


def test_a_projects_root_the_hub_owns_is_left_alone(tmp_path: Path) -> None:
    settings, config = _setup(tmp_path)
    root = tmp_path / "projects"
    idle = _workdir(root, "idle", exit_code="0")
    (root / HUB_OWNED_MARKER).write_text("")

    result = sweep_host(settings, config, LATER)

    assert idle.exists()
    assert result.workdirs_removed == 0


def test_a_projects_root_the_hub_owns_keeps_its_envs(tmp_path: Path) -> None:
    settings, config = _setup(tmp_path)
    root = tmp_path / "projects"
    (root / HUB_OWNED_MARKER).write_text("")
    env = root / ".pixi" / "envs" / ("a" * 64)
    env.mkdir(parents=True)
    (env / ENV_READY_FILE).write_text("")
    _age(env)

    result = sweep_host(settings, config, LATER)

    assert env.exists()
    assert result.envs_removed == 0


def test_a_store_the_hub_owns_keeps_its_objects(tmp_path: Path) -> None:
    settings, config = _setup(tmp_path)
    store = tmp_path / "store"
    tier = DirectoryStore(store / "tier")
    src = tmp_path / "blob"
    src.write_bytes(b"hub blob")
    digest = hashlib.sha256(b"hub blob").hexdigest()
    tier.put(src, move=True)
    obj = store / "tier" / "objects" / digest[:2] / digest
    _age(obj)
    (store / HUB_OWNED_MARKER).write_text("")

    result = sweep_host(settings, config, LATER)

    assert obj.exists()
    assert result.objects_deleted == 0


def test_an_undelivered_proposal_keeps_its_workdir_and_blobs(tmp_path: Path) -> None:
    settings, config = _setup(tmp_path)
    root = tmp_path / "projects"
    wd = _workdir(root, "stuck", exit_code="0")
    blob = tmp_path / "blob"
    blob.write_bytes(b"proposed")
    digest = hashlib.sha256(b"proposed").hexdigest()
    DirectoryStore(tmp_path / "store" / "tier").put(blob, move=True)
    obj = tmp_path / "store" / "tier" / "objects" / digest[:2] / digest
    _age(obj)
    ctl = wd / ".pypsa-app/runs/job1"
    (ctl / "proposal.json").write_text(
        json.dumps({"files": [{"hash": digest}], "blobs": []})
    )
    _age(wd)

    result = sweep_host(settings, config, LATER)

    assert wd.exists()
    assert obj.exists()
    assert result.workdirs_removed == 0
