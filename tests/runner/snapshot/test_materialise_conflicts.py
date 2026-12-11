"""Materialise leaves local conflicts alone instead of writing past them."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from typing import TYPE_CHECKING

import pytest

from runner.plugin.pypsa_app_snapshot import gitbundle, materialise, publish
from runner.plugin.pypsa_app_snapshot.client import RowsFileStore
from runner.plugin.pypsa_app_snapshot.materialise import (
    _fetch_missing,
    _place_links,
)
from runner.plugin.pypsa_app_snapshot.publish import Producer
from runner.plugin.pypsa_app_snapshot.site import materialise_site
from tests.runner.snapshot.helpers import (
    REGISTERED,
    _linked_repo,
    _two_versions,
    git,
    put,
)

if TYPE_CHECKING:
    from pathlib import Path

    from runner.plugin.pypsa_app_snapshot import HttpStore


def _second(tmp_path: Path, store: HttpStore, files: dict[str, bytes]):
    src, work, tier, first = _two_versions(tmp_path, store, {"config.yaml": b"c"})
    for rel, data in files.items():
        put(src, rel, data, 1_600_000_002)
    publish(src, tmp_path / "src-tier", store, base=first, producer=Producer("run"))
    second = store.snapshot(None)
    assert second is not None
    return work, tier, second


def test_a_symlinked_ancestor_does_not_redirect_a_row(
    tmp_path: Path, store: HttpStore
) -> None:
    work, tier, second = _second(tmp_path, store, {"outputs/new.csv": b"remote"})
    outside = tmp_path / "other-directory"
    outside.mkdir()
    (work / "outputs").symlink_to(outside)

    result = materialise(
        second, work, tier, store, copy_if=lambda _r: True, **REGISTERED
    )

    assert not (outside / "new.csv").exists()
    assert (work / "outputs").is_symlink()
    assert result.skipped == 1


class _NoFetch:
    """A store that fails on fetching one digest and delegates the rest."""

    def __init__(self, inner: HttpStore, digest: str) -> None:
        self._inner = inner
        self._digest = digest

    def __getattr__(self, name: str):
        return getattr(self._inner, name)

    def fetch(self, digest: str, dest: Path) -> None:
        assert digest != self._digest, "blob of a blocked row was fetched"
        self._inner.fetch(digest, dest)


def test_a_row_under_a_kept_link_is_neither_fetched_nor_adopted(
    tmp_path: Path, store: HttpStore
) -> None:
    work, tier, second = _second(tmp_path, store, {"results/new.csv": b"remote"})
    outside = tmp_path / "scratch"
    outside.mkdir()
    (outside / "new.csv").write_bytes(b"remote")
    (work / "results").symlink_to(outside)
    digest = hashlib.sha256(b"remote").hexdigest()

    result = materialise(
        second,
        work,
        tier,
        _NoFetch(store, digest),
        copy_if=lambda _r: True,
        **REGISTERED,
    )

    assert not (tier / "objects").exists() or not list((tier / "objects").rglob(digest))
    assert result.adopted == 0
    assert result.skipped == 1
    assert (work / "results").is_symlink()


def test_a_symlinked_ancestor_is_skipped_without_keep_local(
    tmp_path: Path, store: HttpStore
) -> None:
    work, tier, second = _second(tmp_path, store, {"outputs/new.csv": b"remote"})
    outside = tmp_path / "other-directory"
    outside.mkdir()
    (work / "outputs").symlink_to(outside)

    materialise(second, work, tier, store, copy_if=lambda _r: True, prune="none")

    assert not (outside / "new.csv").exists()


def test_a_local_file_on_a_rows_ancestor_survives_settlement(
    tmp_path: Path, store: HttpStore
) -> None:
    work, tier, second = _second(
        tmp_path,
        store,
        {"outputs/a/b": b"remote", "results/other.csv": b"other"},
    )
    (work / "outputs").mkdir()
    (work / "outputs/a").write_bytes(b"user's own")

    materialise(second, work, tier, store, copy_if=lambda _r: True, **REGISTERED)

    assert (work / "outputs/a").read_bytes() == b"user's own"
    assert (work / "results/other.csv").read_bytes() == b"other"


def test_an_edit_after_the_scan_survives_settlement(
    tmp_path: Path, store: HttpStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    work, tier, second = _second(tmp_path, store, {"config.yaml": b"c2"})
    module = sys.modules["runner.plugin.pypsa_app_snapshot.materialise"]
    real = module._place_plan

    def edit_then_place(*args: object, **kwargs: object):
        (work / "config.yaml").write_bytes(b"user edit during settlement")
        return real(*args, **kwargs)

    monkeypatch.setattr(module, "_place_plan", edit_then_place)
    result = materialise(
        second, work, tier, store, copy_if=lambda _r: True, **REGISTERED
    )

    assert (work / "config.yaml").read_bytes() == b"user edit during settlement"
    assert result.skipped == 1


def test_a_known_prune_removes_an_absent_conflicting_path(tmp_path: Path) -> None:
    workdir = tmp_path / "work"
    (workdir / "results").mkdir(parents=True)
    (workdir / "results" / "a").write_bytes(b"old bytes")
    (workdir / "results" / "unrelated").write_bytes(b"mine")
    rows = tmp_path / "rows.json"
    row = {
        "path": "results/a",
        "hash": hashlib.sha256(b"new").hexdigest(),
        "size": 3,
        "mtime_ns": None,
        "mode": None,
    }
    rows.write_text(
        json.dumps({"version": 3, "base_version": 2, "cause": "write", "files": [row]})
    )

    materialise_site(
        workdir, tmp_path / "tier", RowsFileStore(rows), retrieved=["results"]
    )

    assert not (workdir / "results" / "a").exists()
    assert (workdir / "results" / "unrelated").read_bytes() == b"mine"


def test_an_optional_miss_is_not_counted_as_fetched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = sys.modules["runner.plugin.pypsa_app_snapshot.materialise"]

    def gone(_store: object, _tier: object, digest: str, _size: object) -> None:
        raise FileNotFoundError(digest)

    monkeypatch.setattr(module, "fetch_blob", gone)
    digest = "a" * 64
    fetched = _fetch_missing(
        None,
        tmp_path,
        {digest: 1},
        None,
        1,
        {digest},
        {digest: "x"},  # type: ignore[arg-type]
    )
    assert fetched == 0


def test_a_tracked_link_through_a_tracked_link_stays_inside(
    tmp_path: Path, store: HttpStore
) -> None:
    src = tmp_path / "src"
    _linked_repo(src, {})
    (src / "real").mkdir()
    (src / "real/keep").write_text("k")
    (src / "a/b").mkdir(parents=True)
    (src / "a/b/c").symlink_to("../../real")
    (src / "leak").symlink_to("a/b/c/../../secret")
    git(src, "add", "-A")
    git(src, "commit", "-qm", "links")
    publish(src, tmp_path / "src-tier", store, base=None, producer=Producer("run"))
    snap = store.snapshot(None)
    assert snap is not None

    mirror = tmp_path / "ws" / "mirror"
    mirror.parent.mkdir()
    materialise(snap, mirror, tmp_path / "mirror-tier", store)

    assert not (mirror / "leak").is_symlink()


def test_a_link_reached_through_an_outside_folder_is_not_unlinked(
    tmp_path: Path,
) -> None:
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "data.txt").write_text("x")
    (shared / "latest").symlink_to("data.txt")
    work = tmp_path / "work"
    work.mkdir()
    (work / "out").symlink_to(shared)

    _place_links(work, {"out/latest": "other"}, set())

    assert (shared / "latest").readlink().name == "data.txt"


def _tracked(tmp_path: Path, target: bytes) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "link").symlink_to(os.fsdecode(target))
    subprocess.run(["git", "-C", str(tmp_path), "add", "link"], check=True)
    return tmp_path


def test_a_non_utf8_link_target_is_decoded_from_the_filesystem(
    tmp_path: Path,
) -> None:
    _tracked(tmp_path, b"bad\xffname")
    assert gitbundle.tracked_links(tmp_path) == {"link": os.fsdecode(b"bad\xffname")}


def test_a_carriage_return_in_a_link_target_survives(tmp_path: Path) -> None:
    _tracked(tmp_path, b"a\rb")
    assert gitbundle.tracked_links(tmp_path) == {"link": "a\rb"}


def test_a_pruned_link_leaves_its_rows_in_a_real_folder(
    tmp_path: Path, store: HttpStore
) -> None:
    work, tier, second = _second(tmp_path, store, {"results/a": b"remote"})
    data = tmp_path / "data"
    data.mkdir()
    (work / "results").symlink_to(data)

    result = materialise(second, work, tier, store, copy_if=lambda _r: True)

    assert not (work / "results").is_symlink()
    assert (work / "results/a").read_bytes() == b"remote"
    assert not any(data.iterdir())
    assert result.skipped == 0


def test_a_known_prune_places_rows_where_the_link_was_known(
    tmp_path: Path, store: HttpStore
) -> None:
    src, work, tier, _first = _two_versions(tmp_path, store, {"results": b"file"})
    (src / "results").unlink()
    put(src, "results/a", b"remote", 1_600_000_002)
    publish(src, tmp_path / "src-tier", store, base=None, producer=Producer("run"))
    second = store.snapshot(None)
    assert second is not None
    data = tmp_path / "data"
    data.mkdir()
    (work / "results").unlink()
    (work / "results").symlink_to(data)

    materialise(second, work, tier, store, copy_if=lambda _r: True, prune="known")

    assert (work / "results/a").read_bytes() == b"remote"
    assert not any(data.iterdir())


def test_a_local_file_on_a_rows_ancestor_is_skipped_without_keep_local(
    tmp_path: Path, store: HttpStore
) -> None:
    work, tier, second = _second(tmp_path, store, {"outputs/a/b": b"remote"})
    (work / "outputs").mkdir()
    (work / "outputs/a").write_bytes(b"user's own")

    result = materialise(
        second, work, tier, store, copy_if=lambda _r: True, prune="known"
    )

    assert (work / "outputs/a").read_bytes() == b"user's own"
    assert result.skipped == 1


def test_a_tracked_link_onto_a_local_outside_link_is_dropped(
    tmp_path: Path, store: HttpStore
) -> None:
    src = tmp_path / "src"
    _linked_repo(src, {})
    (src / "l").symlink_to("out")
    git(src, "add", "-A")
    git(src, "commit", "-qm", "link")
    publish(src, tmp_path / "src-tier", store, base=None, producer=Producer("run"))
    snap = store.snapshot(None)
    assert snap is not None
    outside = tmp_path / "outside"
    outside.mkdir()
    mirror = tmp_path / "ws" / "mirror"
    mirror.mkdir(parents=True)
    (mirror / "out").symlink_to(outside)

    materialise(snap, mirror, tmp_path / "mirror-tier", store, prune="none")

    assert not (mirror / "l").is_symlink()


def test_a_failing_cat_file_raises_git_error(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q")
    blob = (
        subprocess.run(
            ["git", "hash-object", "-w", "--stdin"],
            cwd=tmp_path,
            input=b"x",
            capture_output=True,
            check=True,
        )
        .stdout.decode()
        .strip()
    )
    subprocess.run(
        ["git", "update-index", "--add", "--cacheinfo", f"120000,{blob},l"],
        cwd=tmp_path,
        check=True,
    )
    (tmp_path / ".git/objects" / blob[:2] / blob[2:]).chmod(0o600)
    (tmp_path / ".git/objects" / blob[:2] / blob[2:]).unlink()

    with pytest.raises(gitbundle.GitError):
        gitbundle.tracked_links(tmp_path)
