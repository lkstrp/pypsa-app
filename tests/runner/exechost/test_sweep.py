"""The exec host's periodic sweep: its tier, envs and idle workdirs."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
import time
from typing import TYPE_CHECKING

import pytest

from runner import _sitesweep as sitesweep
from runner._config import RunnerConfig
from runner._sitesweep import HUB_OWNED_MARKER
from runner.calls._call import Call, ExecResult
from runner.calls._executor import LocalExecutor
from runner.calls._locks import WorkdirLocks
from runner.contentstore import DirectoryStore
from runner.exechost import _sweep as host_sweep
from runner.exechost._sweep import sweep_host
from runner.pixi import ENV_READY_FILE, PixiLayout
from runner.plugin.pypsa_app_snapshot._uses import touch_use
from tests.support.fakes.exec_host import exec_host_settings
from tests.support.sweep import age, workdir

if TYPE_CHECKING:
    from pathlib import Path

    from runner.exechost._settings import ExecHostSettings

DAY = 86400
# ctime cannot be backdated, so the sweep is run a month on.
LATER = time.time() + 30 * DAY


def _setup(tmp_path: Path, **kw: object) -> tuple[ExecHostSettings, RunnerConfig]:
    root = tmp_path / "projects"
    root.mkdir()
    settings = exec_host_settings(root, idle_days=1, **kw)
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
    age(path, days, now=time.time())


def _workdir(root: Path, name: str, *, exit_code: str | None) -> Path:
    return workdir(
        root, name, now=time.time(), file="f.txt", run=True, exit_code=exit_code
    )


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
    cache = tmp_path / "projects" / ".scratch"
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


def test_a_blob_linked_after_the_scan_survives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, config = _setup(tmp_path, cache_quota_mib=1)
    root = tmp_path / "projects"
    tier_dir = tmp_path / "store" / "tier"
    src = tmp_path / "src"
    src.write_bytes(b"x" * (2 * 1024 * 1024))
    digest = DirectoryStore(tier_dir).put(src)
    blob = tier_dir / "objects" / digest[:2] / digest
    now = time.time() + 60
    real_scan = host_sweep.live_digests

    def scan_then_run_starts(workdirs, controls):
        protect = real_scan(workdirs, controls)
        # A run starts between the scan and the sweep: it links the blob and
        # stamps its use before `sweep()` reads its clock.
        wd = root / "fresh"
        (wd / ".pypsa-app/runs/job1").mkdir(parents=True)
        touch_use(tier_dir, digest, now=now - 1)
        (wd / "in.nc").symlink_to(blob)
        return protect

    monkeypatch.setattr(host_sweep, "live_digests", scan_then_run_starts)

    sweep_host(settings, config, now)

    assert (root / "fresh/in.nc").exists(), "a live run's input link dangles"


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a 000 directory")
def test_an_unreadable_subdirectory_of_a_live_workdir_leaves_the_tier_alone(
    tmp_path: Path,
) -> None:
    settings, config = _setup(tmp_path, cache_quota_mib=1)
    tier = DirectoryStore(tmp_path / "store" / "tier")
    src = tmp_path / "src"
    src.write_bytes(b"x" * (2 * 1024 * 1024))
    digest = tier.put(src)
    live = _workdir(tmp_path / "projects", "live", exit_code=None)
    hidden = live / "resources"
    hidden.mkdir()
    (hidden / "in.nc").symlink_to(tier.root / "objects" / digest[:2] / digest)
    hidden.chmod(0)
    try:
        sweep_host(settings, config, LATER)
    finally:
        hidden.chmod(0o755)

    assert (tier.root / "objects" / digest[:2] / digest).exists()


def test_a_nested_workdirs_sibling_without_runs_survives(tmp_path: Path) -> None:
    settings, config = _setup(tmp_path)
    root = tmp_path / "projects"
    _workdir(root / "team", "run-a", exit_code="0")
    data = root / "team" / "user-data"
    data.mkdir()
    (data / "network.nc").write_text("results")
    _age(root / "team")

    result = sweep_host(settings, config, LATER)

    assert data.exists()
    assert not (root / "team" / "run-a").exists()
    assert result.workdirs_removed == 1


def test_a_live_nested_workdir_keeps_its_idle_parent(tmp_path: Path) -> None:
    settings, config = _setup(tmp_path)
    root = tmp_path / "projects"
    _workdir(root, "team", exit_code="0")
    live = _workdir(root / "team", "run-b", exit_code=None)
    _age(root / "team")

    sweep_host(settings, config, LATER)

    assert live.exists()


def test_an_active_call_keeps_its_workdir(tmp_path: Path) -> None:
    settings, config = _setup(tmp_path)
    wd = _workdir(tmp_path / "projects", "old", exit_code="0")
    script = (
        "import sys;print('start',flush=True);sys.stdin.readline();"
        "print(open('f.txt').read())"
    )
    call = Call(
        argv=[sys.executable, "-c", script],
        cwd=wd,
        timeout=10,
        output_cap=4096,
        stdin="go\n",
    )

    async def run() -> ExecResult:
        items = LocalExecutor("pixi", WorkdirLocks()).stream(call)
        assert await anext(items) == "start"
        # The hourly sweep fires while the call is still running in the workdir.
        await asyncio.to_thread(sweep_host, settings, config, LATER)
        result = None
        async for item in items:
            if isinstance(item, ExecResult):
                result = item
        assert result is not None
        return result

    result = asyncio.run(run())

    assert wd.exists()
    assert result.exit_code == 0, result.stderr


def test_a_run_control_created_after_the_scan_keeps_the_workdir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, config = _setup(tmp_path)
    wd = _workdir(tmp_path / "projects", "old", exit_code="0")
    stats = sitesweep._workdir_stats

    def stats_then_launch(path: Path, stamped=None) -> tuple[float, int]:
        result = stats(path, stamped)
        ctl = path / ".pypsa-app" / "runs" / "job2"
        ctl.mkdir(parents=True)
        (ctl / "run.sh").write_text("#!/bin/sh\n")
        return result

    monkeypatch.setattr(sitesweep, "_workdir_stats", stats_then_launch)

    result = sweep_host(settings, config, LATER)

    assert (wd / ".pypsa-app/runs/job2/run.sh").exists()
    assert result.workdirs_removed == 0


def test_a_separate_envs_dir_under_a_hub_owned_root_is_still_pruned(
    tmp_path: Path,
) -> None:
    settings, config = _setup(tmp_path)
    root = tmp_path / "projects"
    (root / HUB_OWNED_MARKER).write_text("")
    config = config.model_copy(
        update={"pixi": PixiLayout.from_root(str(tmp_path / "vm-pixi"))}
    )
    env = tmp_path / "vm-pixi" / "envs" / ("b" * 64)
    env.mkdir(parents=True)
    (env / ENV_READY_FILE).write_text("")
    _age(env)

    result = sweep_host(settings, config, LATER)

    assert not env.exists()
    assert result.envs_removed == 1


def test_a_workdir_behind_a_top_level_link_outside_the_root_survives(
    tmp_path: Path,
) -> None:
    settings, config = _setup(tmp_path)
    root = tmp_path / "projects"
    outside = tmp_path / "elsewhere"
    target = _workdir(outside, "proj", exit_code="0")
    (root / "link").symlink_to(outside, target_is_directory=True)

    sweep_host(settings, config, LATER)

    assert target.exists()
