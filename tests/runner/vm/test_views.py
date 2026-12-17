"""Unit tests for `runner._vm.views`, over temp directories."""

from __future__ import annotations

import hashlib
import os
from typing import TYPE_CHECKING

import pytest

from runner._vm.views import ViewRoot, build_views, check_view_roots, view_key

if TYPE_CHECKING:
    from pathlib import Path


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


def test_a_dangling_link_adds_nothing(cwd: Path, store: ViewRoot) -> None:
    (cwd / "gone").symlink_to(store.root / "ff" / "missing")

    views = build_views(cwd, [store])

    assert list(views[store.root].iterdir()) == []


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
