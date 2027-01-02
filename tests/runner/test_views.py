"""Unit tests for `runner._views`, over temp directories."""

from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import os
import shutil
import threading
import time
from typing import TYPE_CHECKING

import pytest

from runner import sweep_views
from runner._views import ViewRoot, build_views, check_view_roots, view_key

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

DAY_S = 86400


@pytest.fixture
def store(tmp_path: Path) -> ViewRoot:
    root = tmp_path / "store"
    root.mkdir()
    return ViewRoot("store", root)


@pytest.fixture
def cwd(tmp_path: Path) -> Path:
    path = tmp_path / "project"
    path.mkdir()
    return path


def test_view_key_is_the_sha256_prefix_of_the_resolved_workdir(
    cwd: Path, tmp_path: Path
) -> None:
    expected = hashlib.sha256(str(cwd.resolve()).encode()).hexdigest()[:16]

    assert view_key(cwd) == expected
    assert view_key(tmp_path / "project" / ".." / "project") == expected


def test_a_linked_file_is_hardlinked_at_its_root_relative_path(
    cwd: Path, store: ViewRoot
) -> None:
    obj = store.root / "ab" / "abcdef"
    obj.parent.mkdir()
    obj.write_text("data")
    (store.root / "ab" / "other").write_text("unlinked")
    (cwd / "sub").mkdir()
    (cwd / "sub" / "era5.nc").symlink_to(obj)

    views = build_views(cwd, [store])

    store_view = views[store.root]
    assert store_view == store.root / ".views" / view_key(cwd)
    linked = store_view / "ab" / "abcdef"
    assert linked.read_text() == "data"
    assert linked.samefile(obj)
    assert not (store_view / "ab" / "other").exists()


def test_a_linked_directory_is_recreated_with_hardlinked_files(
    cwd: Path, store: ViewRoot
) -> None:
    out = store.root / "output-cache" / "rule" / "h1"
    (out / "deep").mkdir(parents=True)
    (out / "a.csv").write_text("a")
    (out / "deep" / "b.csv").write_text("b")
    (store.root / "output-cache" / "rule" / "h2").mkdir()
    (store.root / "output-cache" / "rule" / "h2" / "c").write_text("c")
    (cwd / "results").symlink_to(out)

    views = build_views(cwd, [store])

    view = views[store.root] / "output-cache" / "rule" / "h1"
    assert (view / "a.csv").samefile(out / "a.csv")
    assert (view / "deep" / "b.csv").samefile(out / "deep" / "b.csv")
    assert not (view.parent / "h2").exists()


def test_a_lazy_link_appears_once_its_blob_is_fetched(
    cwd: Path, store: ViewRoot
) -> None:
    blob = store.root / "ab" / "blob"
    (cwd / "big.nc").symlink_to(blob)

    assert list(build_views(cwd, [store])[store.root].iterdir()) == []

    blob.parent.mkdir()
    blob.write_bytes(b"data")
    views = build_views(cwd, [store])

    assert (views[store.root] / "ab" / "blob").read_bytes() == b"data"


def test_links_outside_the_roots_and_in_skipped_dirs_are_ignored(
    cwd: Path, tmp_path: Path, store: ViewRoot
) -> None:
    obj = store.root / "o"
    obj.write_text("x")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.write_text("y")
    (cwd / "out").symlink_to(elsewhere)
    for skipped in (".snakemake", ".git", ".pypsa-app"):
        (cwd / skipped).mkdir()
        (cwd / skipped / "link").symlink_to(obj)

    views = build_views(cwd, [store])

    assert list(views[store.root].iterdir()) == []


def test_a_removed_link_is_pruned_on_the_next_build(cwd: Path, store: ViewRoot) -> None:
    (store.root / "ab").mkdir()
    keep = store.root / "ab" / "keep"
    drop = store.root / "ab" / "drop"
    keep.write_text("k")
    drop.write_text("d")
    (cwd / "keep").symlink_to(keep)
    (cwd / "drop").symlink_to(drop)
    views = build_views(cwd, [store])
    assert (views[store.root] / "ab" / "drop").exists()

    (cwd / "drop").unlink()
    build_views(cwd, [store])

    assert (views[store.root] / "ab" / "keep").exists()
    assert not (views[store.root] / "ab" / "drop").exists()
    assert drop.read_text() == "d"


def test_check_passes_for_a_root_that_takes_a_hardlink(store: ViewRoot) -> None:
    statuses = check_view_roots([store])

    assert [(s.name, s.ok, s.detail) for s in statuses] == [("store", True, None)]
    assert statuses[0].path == str(store.root)
    assert list((store.root / ".views").iterdir()) == []


def test_check_names_a_missing_root(tmp_path: Path) -> None:
    [status] = check_view_roots([ViewRoot("store", tmp_path / "absent")])

    assert not status.ok
    assert status.detail is not None
    assert "not a directory" in status.detail


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory modes")
def test_check_names_a_root_that_refuses_a_hardlink(store: ViewRoot) -> None:
    (store.root / ".views").mkdir()
    (store.root / ".views").chmod(0o555)
    try:
        statuses = check_view_roots([store])
    finally:
        (store.root / ".views").chmod(0o755)

    assert [s.ok for s in statuses] == [False]
    assert statuses[0].detail


def test_symlinks_planted_in_the_view_are_not_followed_and_are_removed(
    cwd: Path, store: ViewRoot, tmp_path: Path
) -> None:
    (store.root / "ab").mkdir()
    (store.root / "cd").mkdir()
    (store.root / "ab" / "obj").write_text("one")
    (store.root / "cd" / "obj").write_text("two")
    (cwd / "one").symlink_to(store.root / "ab" / "obj")
    (cwd / "two").symlink_to(store.root / "cd" / "obj")
    views = build_views(cwd, [store])
    view = views[store.root]

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "obj").write_text("host dir file")
    victim = tmp_path / "victim"
    victim.write_text("host file")
    (view / "ab").rename(view / "ab.moved")
    (view / "ab").symlink_to(outside)
    (view / "cd" / "obj").unlink()
    (view / "cd" / "obj").symlink_to(victim)
    (view / "stray").symlink_to(outside)
    (view / "stray-file").symlink_to(victim)

    build_views(cwd, [store])

    assert (outside / "obj").read_text() == "host dir file"
    assert list(outside.iterdir()) == [outside / "obj"]
    assert victim.read_text() == "host file"
    assert not (view / "ab").is_symlink()
    assert (view / "ab" / "obj").samefile(store.root / "ab" / "obj")
    assert not (view / "cd" / "obj").is_symlink()
    assert (view / "cd" / "obj").samefile(store.root / "cd" / "obj")
    assert not (view / "stray").is_symlink()
    assert not (view / "stray").exists()
    assert not (view / "stray-file").is_symlink()
    assert not (view / "stray-file").exists()


def _object(store: ViewRoot, name: str) -> Path:
    path = store.root / "ab" / name
    path.parent.mkdir(exist_ok=True)
    path.write_text(name)
    return path


def _lock_of(view: Path) -> Path:
    return view.with_name(f"{view.name}.lock")


@contextlib.contextmanager
def _held(lock: Path) -> Generator[None]:
    with lock.open("a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield


def test_the_view_of_a_deleted_workdir_goes_with_its_lock(
    cwd: Path, tmp_path: Path, store: ViewRoot
) -> None:
    obj = _object(store, "obj")
    (cwd / "a").symlink_to(obj)
    (cwd / "sub").mkdir()
    gone = build_views(cwd, [store])[store.root]
    other = tmp_path / "other"
    other.mkdir()
    (other / "a").symlink_to(obj)
    kept = build_views(other, [store])[store.root]

    shutil.rmtree(cwd)

    assert sweep_views(store.root) == 1
    assert not gone.exists()
    assert not _lock_of(gone).exists()
    assert (kept / "ab" / "obj").samefile(obj)
    assert _lock_of(kept).exists()


@pytest.mark.parametrize("record", [b"", b"relative", b"/nul\0byte", b"x" * 100_000])
def test_a_view_whose_record_names_no_directory_goes(
    cwd: Path, store: ViewRoot, record: bytes
) -> None:
    view = build_views(cwd, [store])[store.root]
    _lock_of(view).write_bytes(record)

    assert sweep_views(store.root) == 1
    assert not view.exists()


def test_a_view_without_a_lock_file_and_a_lock_without_a_view_go(
    store: ViewRoot,
) -> None:
    views = store.root / ".views"
    (views / ("a" * 16) / "deep").mkdir(parents=True)
    (views / f"{'b' * 16}.lock").touch()

    assert sweep_views(store.root) == 1
    assert list(views.iterdir()) == []


def test_a_root_without_views_is_swept_of_nothing(store: ViewRoot) -> None:
    assert sweep_views(store.root) == 0


def test_an_evicted_blobs_hardlink_goes_and_the_other_links_stay(
    cwd: Path, store: ViewRoot
) -> None:
    keep, evicted, fetched_again = (
        _object(store, name) for name in ("keep", "evicted", "again")
    )
    for obj in (keep, evicted, fetched_again):
        (cwd / obj.name).symlink_to(obj)
    view = build_views(cwd, [store])[store.root]
    evicted.unlink()
    fetched_again.with_name("new").write_text("again")
    fetched_again.with_name("new").replace(fetched_again)

    assert sweep_views(store.root) == 0

    assert [p.name for p in (view / "ab").iterdir()] == ["keep"]
    assert (view / "ab" / "keep").samefile(keep)
    assert fetched_again.read_text() == "again"


def test_a_symlink_planted_in_a_view_is_unlinked_and_never_followed(
    cwd: Path, tmp_path: Path, store: ViewRoot
) -> None:
    view = build_views(cwd, [store])[store.root]
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "file").write_text("host file")
    (view / "dir-link").symlink_to(outside)

    sweep_views(store.root)
    assert not (view / "dir-link").is_symlink()

    (view / "dir-link").symlink_to(outside)
    shutil.rmtree(cwd)

    assert sweep_views(store.root) == 1
    assert (outside / "file").read_text() == "host file"


def test_one_failing_view_is_logged_and_the_others_are_swept(
    cwd: Path, store: ViewRoot, caplog: pytest.LogCaptureFixture
) -> None:
    views = store.root / ".views"
    broken = views / f"{'a' * 16}.lock"
    broken.mkdir(parents=True)
    (views / ("b" * 16)).mkdir()

    assert sweep_views(store.root) == 1
    assert broken.exists()
    assert not (views / ("b" * 16)).exists()
    assert [r.levelname for r in caplog.records] == ["WARNING"]
    assert "a" * 16 in caplog.records[0].getMessage()


def test_a_busy_view_is_skipped(cwd: Path, store: ViewRoot) -> None:
    view = build_views(cwd, [store])[store.root]
    shutil.rmtree(cwd)

    with _held(_lock_of(view)):
        assert sweep_views(store.root) == 0
        assert view.exists()

    assert sweep_views(store.root) == 1


def test_a_folder_outside_every_project_loses_its_view_after_a_day(
    cwd: Path, tmp_path: Path, store: ViewRoot
) -> None:
    project = tmp_path / "live"
    (project / "nested").mkdir(parents=True)
    owned = [build_views(p, [store])[store.root] for p in (project, project / "nested")]
    unowned = build_views(cwd, [store])[store.root]
    now = time.time()

    assert sweep_views(store.root, projects=[project], now=now + DAY_S - 60) == 0
    assert sweep_views(store.root, now=now + 2 * DAY_S) == 0
    assert unowned.exists()

    assert sweep_views(store.root, projects=[project], now=now + DAY_S + 60) == 1

    assert not unowned.exists()
    assert not _lock_of(unowned).exists()
    assert all(view.exists() for view in owned)


def test_a_rebuild_restarts_the_one_day_wait(cwd: Path, store: ViewRoot) -> None:
    view = build_views(cwd, [store])[store.root]
    os.utime(_lock_of(view), (0, 0))

    build_views(cwd, [store])

    assert sweep_views(store.root, projects=[]) == 0
    assert view.exists()


def test_a_build_waiting_on_a_removed_lock_file_gets_a_fresh_view(
    cwd: Path, store: ViewRoot, monkeypatch: pytest.MonkeyPatch
) -> None:
    obj = _object(store, "obj")
    (cwd / "a").symlink_to(obj)
    view = build_views(cwd, [store])[store.root]
    lock = _lock_of(view)
    flock = fcntl.flock
    waiting = threading.Event()

    def announce(fd: int, operation: int) -> None:
        if threading.current_thread() is builder:
            waiting.set()
        flock(fd, operation)

    builder = threading.Thread(target=build_views, args=(cwd, [store]))
    with _held(lock):
        monkeypatch.setattr(fcntl, "flock", announce)
        builder.start()
        assert waiting.wait(5)
        # What a sweep removes while the build waits for the lock.
        shutil.rmtree(view)
        lock.unlink()
    builder.join(5)

    assert not builder.is_alive()
    assert (view / "ab" / "obj").samefile(obj)
    assert lock.read_text() == str(cwd.resolve())


def test_a_failed_record_write_keeps_the_last_record(
    cwd: Path, store: ViewRoot, monkeypatch: pytest.MonkeyPatch
) -> None:
    view = build_views(cwd, [store])[store.root]

    def full(*_: object) -> int:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(os, "pwrite", full)
    with pytest.raises(OSError, match="No space"):
        build_views(cwd, [store])

    assert _lock_of(view).read_bytes() == os.fsencode(cwd.resolve())


def test_the_warning_for_a_failing_view_names_its_workdir(
    cwd: Path,
    store: ViewRoot,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    (cwd / "a").symlink_to(_object(store, "obj"))
    build_views(cwd, [store])
    (cwd / "a").unlink()
    (store.root / "ab" / "obj").unlink()

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise PermissionError

    monkeypatch.setattr(os, "unlink", refuse)
    sweep_views(store.root)

    assert str(cwd.resolve()) in caplog.records[0].getMessage()


def test_a_view_directory_a_run_locked_is_swept(cwd: Path, store: ViewRoot) -> None:
    (cwd / "a").symlink_to(_object(store, "obj"))
    view = build_views(cwd, [store])[store.root]
    (store.root / "ab" / "obj").unlink()
    (view / "ab").chmod(0)

    sweep_views(store.root)

    assert list((view / "ab").iterdir()) == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a 000 directory")
def test_the_view_of_an_unreadable_workdir_is_kept_and_logged(
    tmp_path: Path, store: ViewRoot, caplog: pytest.LogCaptureFixture
) -> None:
    locked = tmp_path / "locked"
    (locked / "project").mkdir(parents=True)
    view = build_views(locked / "project", [store])[store.root]
    locked.chmod(0)
    try:
        removed = sweep_views(store.root)
    finally:
        locked.chmod(0o755)

    assert removed == 0
    assert view.exists()
    assert view.name in caplog.text


def test_the_view_of_an_unreadable_lock_file_is_kept_and_logged(
    cwd: Path,
    store: ViewRoot,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    view = build_views(cwd, [store])[store.root]

    def fail(*_args: object) -> bytes:
        raise OSError(errno.EIO, os.strerror(errno.EIO))

    monkeypatch.setattr(os, "pread", fail)
    removed = sweep_views(store.root)

    assert removed == 0
    assert view.exists()
    assert view.name in caplog.text
