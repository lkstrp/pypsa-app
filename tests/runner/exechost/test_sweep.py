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

from runner._config import RunnerConfig
from runner._sitesweep import HUB_OWNED_MARKER
from runner._views import ViewRoot, build_views
from runner.calls._call import Call, ExecResult
from runner.calls._executor import LocalExecutor
from runner.calls._locks import WorkdirLocks
from runner.contentstore import DirectoryStore
from runner.exechost._sweep import sweep_host
from runner.pixi import ENV_READY_FILE, PixiLayout
from runner.plugin.pypsa_app_snapshot._uses import touch_use
from tests.support.fakes.exec_host import exec_host_settings
from tests.support.sweep import age, env, tier_blob, workdir
from tests.support.waiting import fs_clock_past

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


@pytest.mark.parametrize(
    ("result_file", "app_state"),
    [("data/network.nc", False), ("network.nc", True)],
    ids=["no-app-state", "no-runs"],
)
def test_an_idle_project_without_runs_survives(
    tmp_path: Path, result_file: str, *, app_state: bool
) -> None:
    settings, config = _setup(tmp_path)
    tree = tmp_path / "projects" / "user-project"
    (tree / result_file).parent.mkdir(parents=True)
    (tree / result_file).write_text("results")
    if app_state:
        (tree / ".pypsa-app").mkdir()
        (tree / ".pypsa-app" / "project.json").write_text("{}")
    _age(tree)

    result = sweep_host(settings, config, LATER)

    assert tree.exists()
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


def test_unreferenced_idle_envs_are_pruned(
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
    env = root / ".pixi" / "envs" / ("a" * 64)
    env.mkdir(parents=True)
    (env / ENV_READY_FILE).write_text("")
    _age(env)

    result = sweep_host(settings, config, LATER)

    assert idle.exists()
    assert result.workdirs_removed == 0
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


def test_a_blob_linked_after_the_scan_survives(tmp_path: Path, at_checkpoint) -> None:
    settings, config = _setup(tmp_path, cache_quota_mib=1)
    root = tmp_path / "projects"
    tier_dir = tmp_path / "store" / "tier"
    src = tmp_path / "src"
    src.write_bytes(b"x" * (2 * 1024 * 1024))
    digest = DirectoryStore(tier_dir).put(src)
    blob = tier_dir / "objects" / digest[:2] / digest
    now = time.time() + 60

    def run_starts() -> None:
        # A run starts between the scan and the sweep: it links the blob and
        # stamps its use before `sweep()` reads its clock.
        wd = root / "fresh"
        (wd / ".pypsa-app/runs/job1").mkdir(parents=True)
        touch_use(tier_dir, digest, now=now - 1)
        (wd / "in.nc").symlink_to(blob)

    at_checkpoint("runner.exechost.sweep.scanned", run_starts)

    sweep_host(settings, config, now)

    assert (root / "fresh/in.nc").exists(), "a live run's input link dangles"


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a 000 directory")
def test_an_unreadable_subdirectory_of_a_live_workdir_keeps_only_its_readable_links(
    tmp_path: Path,
) -> None:
    settings, config = _setup(tmp_path)
    tier = tmp_path / "store" / "tier"
    readable, hidden_blob, free = (
        tier_blob(tier, data) for data in (b"readable", b"hidden", b"free")
    )
    live = _workdir(tmp_path / "projects", "live", exit_code=None)
    (live / "out.nc").symlink_to(readable)
    hidden = live / "resources"
    hidden.mkdir()
    (hidden / "in.nc").symlink_to(hidden_blob)
    hidden.chmod(0)
    try:
        result = sweep_host(settings, config, LATER)
    finally:
        hidden.chmod(0o755)

    assert readable.exists()
    assert not hidden_blob.exists()
    assert not free.exists()
    assert result.objects_deleted == 2


@pytest.mark.parametrize(
    "broken",
    [("proposal",), ("exit",), ("manifest",), ("proposal", "exit", "manifest")],
    ids=["proposal", "exit-file", "manifest", "all"],
)
def test_one_broken_project_leaves_the_others_cleaned(
    tmp_path: Path, broken: tuple[str, ...], caplog: pytest.LogCaptureFixture
) -> None:
    settings, config = _setup(tmp_path)
    root = tmp_path / "projects"
    store = ViewRoot("store", tmp_path / "store")
    names = ("broken", "done-a", "done-b")
    blobs, views, envs = {}, {}, {}
    for name in names:
        blobs[name] = tier_blob(store.root / "tier", name.encode())
        wd = _workdir(root, name, exit_code=None if name == "broken" else "0")
        (wd / "in.nc").symlink_to(blobs[name])
        views[name] = build_views(wd, [store])[store.root]
        envs[name] = (
            root
            / ".pixi"
            / "envs"
            / env(root / ".pixi" / "envs", name, 30, now=time.time())
        )
        _age(wd)
    control = root / "broken" / ".pypsa-app" / "runs" / "job1"
    if "proposal" in broken:
        (control / "proposal.json").write_text("not json")
    if "exit" in broken:
        (control / "exitcode").mkdir()
    if "manifest" in broken:
        (root / "broken" / "pixi.toml").write_text("[[[")
        (root / "broken" / "pixi.lock").write_text("version: 6\n")

    result = sweep_host(settings, config, LATER)

    assert [n for n in names if blobs[n].exists()] == ["broken"]
    assert [n for n in names if views[n].exists()] == ["broken"]
    assert [n for n in names if (root / n).exists()] == ["broken"]
    assert not any(e.exists() for e in envs.values())
    assert (result.workdirs_removed, result.objects_deleted) == (2, 2)
    assert result.envs_removed == 3
    if "manifest" in broken:
        assert str(root / "broken") in caplog.text


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a 000 directory")
def test_a_child_that_cannot_be_statted_costs_only_itself(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    settings, config = _setup(tmp_path)
    root = tmp_path / "projects"
    done = [_workdir(root, n, exit_code="0") for n in ("done-a", "done-b")]
    for wd in done:
        _age(wd)
    locked = tmp_path / "locked"
    (locked / "wd").mkdir(parents=True)
    (root / "broken").symlink_to(locked / "wd")
    locked.chmod(0)
    try:
        result = sweep_host(settings, config, LATER)
    finally:
        locked.chmod(0o755)

    assert result.workdirs_removed == 2
    assert not any(wd.exists() for wd in done)
    assert (root / "broken").is_symlink()
    assert str(root / "broken") in caplog.text


def test_a_live_runs_job_storage_is_kept(tmp_path: Path) -> None:
    settings, config = _setup(tmp_path)
    storage = tmp_path / "store" / "tier" / "storage"
    for job in ("gone", "job1"):
        (storage / job).mkdir(parents=True)
        (storage / job / "scratch").write_text("x")
    written = (storage / "job1" / "scratch").stat()
    fs_clock_past(written.st_ctime_ns, tmp_path / "probe")
    wd = _workdir(tmp_path / "projects", "live", exit_code=None)
    control = wd / ".pypsa-app" / "runs" / "job1"
    # The storage is idle, the run's control dir changed just after it.
    between = (written.st_ctime + control.stat().st_ctime) / 2

    sweep_host(settings, config, between + DAY)

    assert (storage / "job1" / "scratch").exists()
    assert not (storage / "gone" / "scratch").exists()

    # A control dir idle as long names no live job, a run can make one.
    sweep_host(settings, config, LATER)

    assert not (storage / "job1" / "scratch").exists()


def test_a_kept_view_loses_the_hardlink_of_an_evicted_object(tmp_path: Path) -> None:
    settings, config = _setup(tmp_path)
    store = ViewRoot("store", tmp_path / "store")
    blob = tier_blob(store.root / "tier", b"idle")
    wd = _workdir(tmp_path / "projects", "kept", exit_code="0")
    (wd / ".pypsa-app" / "runs" / "job1" / "proposal.json").write_text("{}")
    (wd / "in.nc").symlink_to(blob)
    view = build_views(wd, [store])[store.root]
    link = view / blob.relative_to(store.root)

    sweep_host(settings, config, LATER)

    assert view.exists()
    assert not link.exists()


def test_views_of_a_hub_owned_store_are_left_alone(tmp_path: Path) -> None:
    settings, config = _setup(tmp_path)
    view = tmp_path / "store" / ".views" / ("a" * 16)
    view.mkdir(parents=True)
    (tmp_path / "store" / HUB_OWNED_MARKER).write_text("")

    sweep_host(settings, config, LATER)

    assert view.exists()


@pytest.mark.parametrize("step", ["tier", "views"])
def test_envs_are_pruned_when_an_earlier_step_fails(
    tmp_path: Path, step: str, at_checkpoint, caplog: pytest.LogCaptureFixture
) -> None:
    settings, config = _setup(tmp_path)
    envs_dir = tmp_path / "projects" / ".pixi" / "envs"
    idle = envs_dir / env(envs_dir, "idle", 30, now=time.time())
    (tmp_path / "store").mkdir()
    if step == "views":
        (tmp_path / "store" / ".views").write_text("not a directory")
    else:

        def fail() -> None:
            raise RuntimeError(step)

        at_checkpoint("runner.exechost.sweep.scanned", fail)

    result = sweep_host(settings, config, LATER)

    assert not idle.exists()
    assert result.envs_removed == 1
    assert f"the {step} step failed" in caplog.text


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
    tmp_path: Path, at_checkpoint
) -> None:
    settings, config = _setup(tmp_path)
    wd = _workdir(tmp_path / "projects", "old", exit_code="0")

    def launch() -> None:
        ctl = wd / ".pypsa-app" / "runs" / "job2"
        ctl.mkdir(parents=True)
        (ctl / "run.sh").write_text("#!/bin/sh\n")

    at_checkpoint("runner.sitesweep.workdir_measured", launch)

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
