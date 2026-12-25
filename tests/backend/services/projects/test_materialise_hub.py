"""`ensure_current` rebuilds a cold or stale workdir from the project's snapshot."""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import BlobCorruptError
from pypsa_app.backend.models import Job, Project, Run, RunStatus
from pypsa_app.backend.services.projects import files
from pypsa_app.backend.services.projects import publish as hub
from pypsa_app.backend.services.store.tier import durable_tier
from pypsa_app.backend.workdir.paths import local_store, project_dir, store_dir
from runner.plugin.pypsa_app_snapshot._materialise import BlobMissing
from runner.plugin.pypsa_app_snapshot._walk import WALK_STATE, tier_object
from runner.sitetier import tier_root
from tests.support.git import git
from tests.support.hubstore import hub_bucket
from tests.support.settings import settings_override
from tests.support.workdir import put_file

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session


@pytest.fixture
def world(
    store_env, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Session, Project]]:
    db, _user, project = store_env
    for _ in hub_bucket(monkeypatch):
        yield db, project


def _publish(db: Session, project: Project) -> int:
    hub.request_publish(db, project.id, cause="write")
    db.commit()
    result = hub.publish_project(project.id)
    assert result.version is not None
    return result.version


def _init_repo(project: Project) -> None:
    root = project_dir(project)
    shutil.rmtree(root / ".git", ignore_errors=True)
    git("init", "-q", "-b", "main", cwd=root)
    put_file(project, "config.yaml", b"a: 1\n")
    git("add", "config.yaml", cwd=root)
    git("commit", "-qm", "init", cwd=root)
    git("update-ref", "refs/pypsa-app/anchor-1", "HEAD", cwd=root)


def test_a_deleted_workdir_is_rebuilt_with_link_mtimes_and_git_refs(world) -> None:
    db, project = world
    _init_repo(project)
    root = project_dir(project)
    big = put_file(project, "results/net.nc", b"netcdf" * 100)
    big.touch()
    os.utime(big, ns=(1_600_000_000 * 10**9,) * 2)
    head = git("rev-parse", "HEAD", cwd=root)
    _publish(db, project)
    shutil.rmtree(root)

    done = hub.ensure_current(project.id)

    assert done is not None
    assert (root / "results/net.nc").read_bytes() == b"netcdf" * 100
    assert (root / "results/net.nc").is_symlink()
    assert (root / "results/net.nc").lstat().st_mtime_ns == 1_600_000_000 * 10**9
    assert (root / "results/net.nc").readlink().name
    assert git("rev-parse", "HEAD", cwd=root) == head
    assert git("rev-parse", "refs/pypsa-app/anchor-1", cwd=root) == head


def test_a_warm_workdir_at_the_current_version_is_untouched(world) -> None:
    db, project = world
    put_file(project, "a.txt", b"a")
    _publish(db, project)
    put_file(project, "a.txt", b"edited locally")

    assert hub.ensure_current(project.id) is None

    assert (project_dir(project) / "a.txt").read_bytes() == b"edited locally"


def test_a_stale_version_is_brought_forward_and_deleted_files_go(world) -> None:
    db, project = world
    root = project_dir(project)
    put_file(project, "keep.txt", b"keep")
    put_file(project, "gone.txt", b"gone")
    _publish(db, project)
    (root / "gone.txt").unlink()
    v2 = _publish(db, project)
    put_file(project, "gone.txt", b"gone")
    hub._write_marker(root, v2 - 1)

    done = hub.ensure_current(project.id)

    assert done is not None
    assert (root / "keep.txt").read_bytes() == b"keep"
    assert not (root / "gone.txt").exists()
    assert hub._marker_version(root) == v2


def test_a_workdir_with_unpublished_changes_is_left_alone(world) -> None:
    db, project = world
    put_file(project, "a.txt", b"a")
    _publish(db, project)
    hub._write_marker(project_dir(project), 0)
    put_file(project, "a.txt", b"newer")
    hub.request_publish(db, project.id, cause="write")
    db.commit()

    assert hub.ensure_current(project.id) is None

    assert (project_dir(project) / "a.txt").read_bytes() == b"newer"


def test_no_snapshot_means_nothing_to_do(world) -> None:
    _db, project = world
    with new_session() as other:
        assert other.get(Project, project.id).snapshot_version is None
    assert hub.ensure_current(project.id) is None


def test_the_boot_sweep_rebuilds_cold_workdirs_and_logs_failures(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, project = world
    put_file(project, "a.txt", b"a")
    _publish(db, project)
    shutil.rmtree(project_dir(project))

    assert hub.materialise_all() == 1
    assert (project_dir(project) / "a.txt").read_bytes() == b"a"

    shutil.rmtree(project_dir(project))
    monkeypatch.setattr(hub, "ensure_current", lambda _id: 1 / 0)
    assert hub.materialise_all() == 0


def test_a_marker_newer_than_the_snapshot_is_not_rebuilt_over(world) -> None:
    db, project = world
    root = project_dir(project)
    put_file(project, "a.txt", b"a")
    v1 = _publish(db, project)
    put_file(project, "a.txt", b"newer")
    hub._write_marker(root, v1 + 1)

    assert hub._materialise_locked(project.id, hub.bucket(), root, None, None) == (
        None,
        False,
    )

    assert (root / "a.txt").read_bytes() == b"newer"


def test_a_live_run_keeps_the_workdir_but_its_own_entry_may_rebuild(world) -> None:
    db, project = world
    root = project_dir(project)
    put_file(project, "a.txt", b"a")
    v1 = _publish(db, project)
    put_file(project, "a.txt", b"mid-run")
    hub._write_marker(root, v1 - 1)
    run = Run(
        id=uuid.uuid4(), project_id=project.id, workflow="w", status=RunStatus.RUNNING
    )
    db.add(run)
    db.commit()

    assert hub.ensure_current(project.id) is None
    assert (root / "a.txt").read_bytes() == b"mid-run"

    assert hub.ensure_current(project.id, own_run=run.id) is not None
    assert (root / "a.txt").read_bytes() == b"a"


def _lazy_world(world, monkeypatch: pytest.MonkeyPatch):
    db, project = world
    settings_override(mode="server", store={"lazy_min_bytes": 100})
    root = project_dir(project)
    put_file(project, "big.nc", b"b" * 500)
    put_file(project, "small.nc", b"s" * 10)
    v = _publish(db, project)
    shutil.rmtree(root)
    return project, root, v


def test_a_large_row_is_a_dangling_link_and_a_small_one_a_file(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, root, _v = _lazy_world(world, monkeypatch)

    assert hub.ensure_current(project.id) is not None

    assert (root / "big.nc").is_symlink()
    assert not (root / "big.nc").exists()
    assert (root / "small.nc").read_bytes() == b"s" * 10


def test_a_git_tracked_row_is_a_file_however_large(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, project = world
    settings_override(mode="server", store={"lazy_min_bytes": 100})
    _init_repo(project)
    root = project_dir(project)
    put_file(project, "config.yaml", b"a: 1\n" * 100)
    git("add", "config.yaml", cwd=root)
    git("commit", "-qm", "big", cwd=root)
    _publish(db, project)
    shutil.rmtree(root)

    hub.ensure_current(project.id)

    assert (root / "config.yaml").read_bytes() == b"a: 1\n" * 100


def test_fetch_into_tier_fetches_once_and_returns_the_object(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, root, _v = _lazy_world(world, monkeypatch)
    hub.ensure_current(project.id)
    digest = (root / "big.nc").readlink().name

    path = hub.fetch_into_tier(digest, 500)

    assert path.read_bytes() == b"b" * 500
    assert (root / "big.nc").read_bytes() == b"b" * 500


def test_a_lazy_link_with_corrupt_bucket_bytes_is_corrupt_not_gone(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _project = world
    project, root, _v = _lazy_world(world, monkeypatch)
    hub.ensure_current(project.id)
    digest = (root / "big.nc").readlink().name
    hub.bucket().put_bytes(f"objects/{digest}", b"x" * 500)
    tier_object(Path(tier_root(str(store_dir()))), digest).unlink(missing_ok=True)

    with pytest.raises(BlobCorruptError) as caught:
        asyncio.run(files.materialize_file(db, project, "big.nc"))

    assert caught.value.digest == digest


def test_eager_fills_dangling_links_at_the_current_version(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, root, _v = _lazy_world(world, monkeypatch)
    hub.ensure_current(project.id)
    assert not (root / "big.nc").exists()

    assert hub.ensure_current(project.id) is None
    assert not (root / "big.nc").exists()
    assert hub.ensure_current(project.id, eager=True) is not None

    assert (root / "big.nc").read_bytes() == b"b" * 500
    assert hub.ensure_current(project.id, eager=True) is None


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_local_ensure_current_links_large_rows_and_copies_small_ones(
    store_env,
) -> None:
    db, _user, project = store_env
    settings_override(store={"lazy_min_bytes": 100})
    root = project_dir(project)
    put_file(project, "big.nc", b"b" * 500)
    put_file(project, "small.nc", b"s" * 10)
    _publish(db, project)
    shutil.rmtree(root)

    assert hub.ensure_current(project.id) is not None

    assert (root / "big.nc").is_symlink()
    assert (root / "big.nc").read_bytes() == b"b" * 500
    assert not (root / "small.nc").is_symlink()
    assert (root / "small.nc").read_bytes() == b"s" * 10


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_a_registered_project_gets_copies_and_no_link_for_a_missing_retrieved_blob(
    registered_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _user, project = registered_env
    settings_override(store={"lazy_min_bytes": 100})
    project.model_id = "pypsa-eur"
    db.commit()
    root = project_dir(project)
    put_file(project, "big.nc", b"b" * 500)
    cutout = put_file(project, "cutouts/c.nc", b"c" * 500)
    _publish(db, project)
    local_store().local_path(hashlib.sha256(b"c" * 500).hexdigest()).unlink()
    (root / "big.nc").unlink()
    cutout.unlink()
    hub._write_marker(root, 0)

    assert hub.ensure_current(project.id) is not None

    assert not (root / "big.nc").is_symlink()
    assert (root / "big.nc").read_bytes() == b"b" * 500
    assert not (root / "cutouts" / "c.nc").is_symlink()
    assert not (root / "cutouts" / "c.nc").exists()


def test_a_registered_git_directory_keeps_its_refs_and_head(
    registered_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _user, project = registered_env
    root = project_dir(project)
    _init_repo(project)
    _publish(db, project)
    git("checkout", "-q", "-b", "mine", cwd=root)
    git("update-ref", "-d", "refs/pypsa-app/anchor-1", cwd=root)
    head = git("rev-parse", "HEAD", cwd=root)
    refs = git("for-each-ref", cwd=root)
    hub._write_marker(root, 0)

    assert hub.ensure_current(project.id) is not None

    assert git("symbolic-ref", "HEAD", cwd=root).strip() == "refs/heads/mine"
    assert git("rev-parse", "HEAD", cwd=root) == head
    assert git("for-each-ref", cwd=root) == refs


def test_a_registered_directory_gets_no_tracked_link_back(registered_env) -> None:
    db, _user, project = registered_env
    root = project_dir(project)
    _init_repo(project)
    (root / "current").symlink_to("results/later")
    git("add", "current", cwd=root)
    git("commit", "-qm", "link", cwd=root)
    _publish(db, project)
    (root / "current").unlink()
    hub._write_marker(root, 0)

    assert hub.ensure_current(project.id) is not None

    assert not (root / "current").is_symlink()


def test_a_bucket_eager_materialise_fills_retrieved_rows(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, project = world
    settings_override(mode="server", store={"lazy_min_bytes": 100})
    project.model_id = "pypsa-eur"
    db.commit()
    root = project_dir(project)
    put_file(project, "cutouts/c.nc", b"c" * 500)
    _publish(db, project)
    shutil.rmtree(root)

    assert hub.ensure_current(project.id, eager=True) is not None

    assert (root / "cutouts" / "c.nc").read_bytes() == b"c" * 500


def _tree_state(root) -> dict[str, tuple[int, int, int]]:
    out = {}
    for path in sorted(root.rglob("*")):
        st = path.lstat()
        out[str(path.relative_to(root))] = (st.st_mode, st.st_size, st.st_mtime_ns)
    return out


def _live_run(db: Session, project: Project) -> None:
    db.add(
        Run(
            id=uuid.uuid4(),
            project_id=project.id,
            workflow="w",
            status=RunStatus.RUNNING,
        )
    )
    db.commit()


def test_a_live_run_still_fills_the_tier_for_eager_and_leaves_the_tree_alone(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _p = world
    project, root, _v = _lazy_world(world, monkeypatch)
    hub.ensure_current(project.id)
    digest = hashlib.sha256(b"b" * 500).hexdigest()
    tier = Path(tier_root(str(store_dir())))
    assert not tier_object(tier, digest).exists()
    _live_run(db, project)
    before = _tree_state(root)
    state = (root / WALK_STATE).read_bytes()
    marker = hub.snapshot_marker(root).read_bytes()

    done = hub.ensure_current(project.id, eager=True)

    assert done is not None
    assert done.fetched == 1
    assert tier_object(tier, digest).read_bytes() == b"b" * 500
    assert _tree_state(root) == before
    assert (root / WALK_STATE).read_bytes() == state
    assert hub.snapshot_marker(root).read_bytes() == marker
    assert hub.ensure_current(project.id, eager=True) is None


def test_eager_on_a_current_tree_fills_the_tier_and_leaves_the_tree_alone(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, root, _v = _lazy_world(world, monkeypatch)
    hub.ensure_current(project.id)
    # An unpublished edit, with no publish request yet to hold the restore.
    (root / "notes.md").write_bytes(b"unpublished")
    before = _tree_state(root)
    state = (root / WALK_STATE).read_bytes()
    marker = hub.snapshot_marker(root).read_bytes()

    done = hub.ensure_current(project.id, eager=True)

    assert done is not None
    assert done.fetched == 1
    assert (root / "big.nc").read_bytes() == b"b" * 500
    assert _tree_state(root) == before
    assert (root / WALK_STATE).read_bytes() == state
    assert hub.snapshot_marker(root).read_bytes() == marker


def test_a_live_run_fetches_nothing_without_eager(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _p = world
    project, _root, _v = _lazy_world(world, monkeypatch)
    hub.ensure_current(project.id)
    _live_run(db, project)
    digest = hashlib.sha256(b"b" * 500).hexdigest()

    assert hub.ensure_current(project.id) is None
    assert not tier_object(Path(tier_root(str(store_dir()))), digest).exists()


def test_a_deleted_workdir_gets_its_folder_and_link_back(world) -> None:
    db, project = world
    root = project_dir(project)
    put_file(project, "results/a.csv", b"a")
    (root / "results/plots").mkdir()
    (root / "latest").symlink_to("results/a.csv")
    _publish(db, project)
    shutil.rmtree(root)

    assert hub.ensure_current(project.id) is not None

    assert (root / "results/plots").is_dir()
    assert str((root / "latest").readlink()) == "results/a.csv"
    assert (root / "latest").read_bytes() == b"a"


def test_eager_on_a_current_tree_raises_for_a_required_blob_the_store_lacks(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, _root, _v = _lazy_world(world, monkeypatch)
    hub.ensure_current(project.id)
    digest = hashlib.sha256(b"b" * 500).hexdigest()
    local_store().local_path(digest).unlink(missing_ok=True)
    tier_object(Path(tier_root(str(store_dir()))), digest).unlink(missing_ok=True)
    hub.bucket().delete_keys([f"objects/{digest}"])

    # The merge base raised here, so the worker recorded `workdir_unavailable`.
    with pytest.raises((BlobMissing, FileNotFoundError)):
        hub.ensure_current(project.id, eager=True)


def test_eager_on_a_current_tree_adopts_a_regular_file_holding_the_missing_blob(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, root, _v = _lazy_world(world, monkeypatch)
    hub.ensure_current(project.id)
    data = b"b" * 500
    digest = hashlib.sha256(data).hexdigest()
    local_store().local_path(digest).unlink(missing_ok=True)
    tier_object(Path(tier_root(str(store_dir()))), digest).unlink(missing_ok=True)
    hub.bucket().delete_keys([f"objects/{digest}"])
    links = [
        p for p in root.rglob("*") if p.is_symlink() and digest in str(p.readlink())
    ]
    assert links
    links[0].unlink()
    links[0].write_bytes(data)

    hub.ensure_current(project.id, eager=True)
    assert tier_object(Path(tier_root(str(store_dir()))), digest).exists()


def _rows(project: Project) -> set[str]:
    snap = hub.HubStore(new_session, durable_tier(), project.id).snapshot(None)
    assert snap is not None
    return {f.path for f in snap.files} | {e.path for e in snap.entries}


def test_a_refused_entry_advances_the_marker_and_survives_the_next_publish(
    world,
) -> None:
    db, project = world
    root = project_dir(project)
    put_file(project, "a.txt", b"a1")
    v1 = _publish(db, project)
    put_file(project, "a.txt", b"a2")
    (root / "slot").mkdir()
    v2 = _publish(db, project)
    put_file(project, "a.txt", b"a1")
    (root / "slot").rmdir()
    os.mkfifo(root / "slot")
    hub._write_marker(root, v1)

    done = hub.ensure_current(project.id)

    assert done is not None
    assert done.refused == ("slot",)
    assert (root / "a.txt").read_bytes() == b"a2"
    assert hub._marker_version(root) == v2

    put_file(project, "b.txt", b"b")
    v3 = _publish(db, project)

    assert v3 > v2
    assert _rows(project) == {"a.txt", "b.txt", "slot"}
    assert hub._marker_version(root) == v3


def _below_snapshot(db: Session, project: Project) -> tuple[Path, int]:
    """A published `a.txt`, edited in a workdir whose marker sits below the snapshot."""
    root = project_dir(project)
    put_file(project, "a.txt", b"a")
    v = _publish(db, project)
    put_file(project, "a.txt", b"edited")
    hub._write_marker(root, v - 1)
    return root, v


def test_a_live_run_below_the_snapshot_holds_without_eager(world) -> None:
    db, project = world
    root, v = _below_snapshot(db, project)
    _live_run(db, project)

    assert hub.sync_to_snapshot(project.id) == (None, True)

    assert (root / "a.txt").read_bytes() == b"edited"
    assert hub._marker_version(root) == v - 1


def test_a_live_run_below_the_snapshot_holds_and_eager_fills_only_the_tier(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _p = world
    project, root, v = _lazy_world(world, monkeypatch)
    hub.ensure_current(project.id)
    hub._write_marker(root, v - 1)
    _live_run(db, project)
    before = _tree_state(root)

    done, held = hub.sync_to_snapshot(project.id, eager=True)

    assert held is True
    assert done is not None
    assert done.fetched == 1
    assert (root / "big.nc").read_bytes() == b"b" * 500
    assert _tree_state(root) == before
    assert hub._marker_version(root) == v - 1


def test_a_live_run_on_a_current_tree_with_eager_is_not_held(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _p = world
    project, root, v = _lazy_world(world, monkeypatch)
    hub.ensure_current(project.id)
    _live_run(db, project)

    done, held = hub.sync_to_snapshot(project.id, eager=True)

    assert held is False
    assert done is not None
    assert done.fetched == 1
    assert hub._marker_version(root) == v


def test_a_pending_publish_does_not_hold_a_missing_workdir(world) -> None:
    db, project = world
    root = project_dir(project)
    put_file(project, "a.txt", b"a")
    v = _publish(db, project)
    shutil.rmtree(root)
    hub.request_publish(db, project.id, cause="write")
    db.commit()

    done, held = hub.sync_to_snapshot(project.id)

    assert held is False
    assert done is not None
    assert (root / "a.txt").read_bytes() == b"a"
    assert hub._marker_version(root) == v


def test_a_pending_publish_holds_a_workdir_below_the_snapshot(world) -> None:
    db, project = world
    root, _v = _below_snapshot(db, project)
    hub.request_publish(db, project.id, cause="write")
    db.commit()

    assert hub.sync_to_snapshot(project.id) == (None, True)

    assert (root / "a.txt").read_bytes() == b"edited"


def test_started_only_holds_for_a_queued_run_once_its_job_is_claimed(world) -> None:
    db, project = world
    root, v = _below_snapshot(db, project)
    run = Run(
        id=uuid.uuid4(), project_id=project.id, workflow="w", status=RunStatus.QUEUED
    )
    job = Job(kind="run", ref_id=run.id)
    db.add_all([run, job])
    db.commit()

    done, held = hub.sync_to_snapshot(project.id, started_only=True)

    assert held is False
    assert done is not None
    assert (root / "a.txt").read_bytes() == b"a"

    (root / "a.txt").unlink()
    put_file(project, "a.txt", b"edited")
    hub._write_marker(root, v - 1)
    job.claimed_by = uuid.uuid4()
    db.commit()

    assert hub.sync_to_snapshot(project.id, started_only=True) == (None, True)
    assert (root / "a.txt").read_bytes() == b"edited"


@pytest.mark.parametrize("started_only", [False, True])
def test_a_running_run_holds_with_or_without_started_only(
    world, *, started_only: bool
) -> None:
    db, project = world
    root, _v = _below_snapshot(db, project)
    _live_run(db, project)

    assert hub.sync_to_snapshot(project.id, started_only=started_only) == (None, True)
    assert (root / "a.txt").read_bytes() == b"edited"


def test_a_registered_project_with_a_bucket_gets_copies_and_keeps_local_files(
    registered_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _user, project = registered_env
    for _ in hub_bucket(monkeypatch):
        settings_override(store={"lazy_min_bytes": 100})
        root = project_dir(project)
        put_file(project, "big.nc", b"b" * 500)
        _publish(db, project)
        (root / "big.nc").unlink()
        put_file(project, "mine.txt", b"local only")
        hub._write_marker(root, 0)

        done, held = hub.sync_to_snapshot(project.id)

        assert held is False
        assert done is not None
        assert not (root / "big.nc").is_symlink()
        assert (root / "big.nc").read_bytes() == b"b" * 500
        assert (root / "mine.txt").read_bytes() == b"local only"


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_local_eager_on_a_current_tree_leaves_a_dangling_retrieved_link(
    store_env,
) -> None:
    db, _user, project = store_env
    settings_override(store={"lazy_min_bytes": 100})
    project.model_id = "pypsa-eur"
    db.commit()
    root = project_dir(project)
    put_file(project, "cutouts/c.nc", b"c" * 500)
    v = _publish(db, project)
    digest = hashlib.sha256(b"c" * 500).hexdigest()
    local_store().local_path(digest).unlink()
    tier_object(Path(tier_root(str(store_dir()))), digest).unlink(missing_ok=True)
    shutil.rmtree(root)
    hub.ensure_current(project.id)
    link = root / "cutouts" / "c.nc"
    assert link.is_symlink()
    assert not link.exists()
    before = _tree_state(root)

    done, held = hub.sync_to_snapshot(project.id, eager=True)

    assert (done, held) == (None, False)
    assert link.is_symlink()
    assert not link.exists()
    assert _tree_state(root) == before
    assert hub._marker_version(root) == v
