"""Rebuilding a workdir from a published snapshot."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from typing import TYPE_CHECKING

import pytest

from runner.plugin.pypsa_app_snapshot import (
    OLD_MTIME_NS,
    FileRow,
    Header,
    Snapshot,
    StoreError,
    fetch_blob,
    materialise,
    publish,
    walk,
)
from runner.plugin.pypsa_app_snapshot.publish import Producer

if TYPE_CHECKING:
    from pathlib import Path

    from runner.plugin.pypsa_app_snapshot import HttpStore
    from tests.support.fakes.storeapi import FakeStoreApi

SECOND = 10**9


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def put(workdir: Path, rel: str, data: bytes, mtime_s: int, mode: int = 0o644) -> None:
    path = workdir / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(mode)
    os.utime(path, ns=(mtime_s * SECOND,) * 2)


def git(workdir: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=workdir,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.fixture
def published(tmp_path: Path, store: HttpStore, api: FakeStoreApi) -> Path:
    """A source workdir with git history, published as version 1."""
    src = tmp_path / "src"
    src.mkdir()
    git(src, "init", "-q", "-b", "main")
    put(src, "config.yaml", b"scenario: a\n", 1_600_000_001)
    put(src, "run.sh", b"#!/bin/sh\n", 1_600_000_002, mode=0o755)
    git(src, "add", "config.yaml", "run.sh")
    git(src, "commit", "-qm", "init")
    git(src, "remote", "add", "origin", "https://example.org/repo.git")
    git(src, "update-ref", "refs/pypsa-app/anchor-1", "HEAD")
    put(src, "results/net.nc", b"network bytes", 1_600_000_003)
    put(src, "results/big.bin", b"0123456789abcdefghij", 1_600_000_004)
    put(src, "results/shared.csv", b"group writable", 1_600_000_008, mode=0o664)
    put(src, ".snakemake/metadata/abc", b"meta", 1_600_000_005)
    put(src, ".snakemake/conda/env", b"skipped", 1_600_000_006)
    put(src, "data/.snakemake_timestamp", b"", 1_600_000_007)
    publish(src, tmp_path / "src-tier", store, base=None, producer=Producer("run"))
    return src


def test_materialise_rebuilds_links_copies_and_git(
    published: Path, tmp_path: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    snap = store.snapshot(None)
    assert snap is not None
    work, tier = tmp_path / "dst", tmp_path / "dst-tier"
    work.mkdir()
    (work / "stale.txt").write_text("left over")
    (work / "emptydir").mkdir()

    seen: list[tuple[int, int]] = []
    result = materialise(
        snap, work, tier, store, progress=lambda d, t: seen.append((d, t))
    )

    # Links keep the snapshot mtime and point into the tier.
    net = work / "results/net.nc"
    assert net.is_symlink()
    assert net.lstat().st_mtime_ns == 1_600_000_003 * SECOND
    assert net.read_bytes() == b"network bytes"
    blob = tier / "objects" / sha(b"network bytes")[:2] / sha(b"network bytes")
    assert os.path.realpath(net) == os.path.realpath(blob)
    assert blob.stat().st_mtime_ns == OLD_MTIME_NS

    # Copies are regular files with mtime and mode.
    meta = work / ".snakemake/metadata/abc"
    assert meta.is_file()
    assert not meta.is_symlink()
    assert meta.stat().st_mtime_ns == 1_600_000_005 * SECOND
    assert (work / "config.yaml").is_file()
    assert not (work / "config.yaml").is_symlink()
    assert (work / "run.sh").stat().st_mode & 0o777 == 0o755
    assert not (work / "data/.snakemake_timestamp").is_symlink()

    # The chunked blob reassembled to its hash.
    big = work / "results/big.bin"
    assert big.read_bytes() == b"0123456789abcdefghij"
    assert api.chunks

    # Excluded and stale paths are gone, git state is back.
    assert not (work / ".snakemake/conda").exists()
    assert not (work / "stale.txt").exists()
    assert not (work / "emptydir").exists()
    assert git(work, "rev-parse", "HEAD") == git(tmp_path / "src", "rev-parse", "HEAD")
    assert git(work, "rev-parse", "refs/pypsa-app/anchor-1") == git(
        tmp_path / "src", "rev-parse", "HEAD"
    )
    assert git(work, "branch", "--show-current") == "main"
    assert git(work, "remote", "get-url", "origin") == "https://example.org/repo.git"
    # The index matches HEAD, so only untracked files show up.
    assert "tracked" not in git(work, "diff", "--cached", "--stat")
    assert git(work, "diff", "--cached", "--name-only") == ""

    # The bundle is fetched ahead of the counted file blobs.
    assert result.fetched == seen[-1][1] + 1 == seen[-1][0] + 1
    assert result.linked + result.copied == len(snap.files)
    assert (work / ".pypsa-app/state/snapshot.json").read_text() == '{"version": 1}'


def test_materialise_leaves_blobs_already_in_the_tier_alone(
    published: Path, tmp_path: Path, store: HttpStore
) -> None:
    snap = store.snapshot(None)
    assert snap is not None
    tier = tmp_path / "dst-tier"
    digest = sha(b"network bytes")
    blob = tier / "objects" / digest[:2] / digest
    blob.parent.mkdir(parents=True)
    blob.write_bytes(b"network bytes")
    os.utime(blob, ns=(1_700_000_000 * SECOND,) * 2)

    materialise(snap, tmp_path / "dst", tier, store)
    assert blob.stat().st_mtime_ns == 1_700_000_000 * SECOND


def test_a_tampered_blob_is_refused(
    published: Path, tmp_path: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    snap = store.snapshot(None)
    assert snap is not None
    api.tamper[sha(b"meta")] = b"evil"
    with pytest.raises(StoreError):
        materialise(snap, tmp_path / "dst", tmp_path / "dst-tier", store)


def test_materialise_then_walk_equals_the_snapshot(
    published: Path, tmp_path: Path, store: HttpStore
) -> None:
    snap = store.snapshot(None)
    assert snap is not None
    work, tier = tmp_path / "dst", tmp_path / "dst-tier"
    materialise(snap, work, tier, store)

    rows = [(w.path, w.hash, w.size, w.mtime_ns, w.mode) for w in walk(work, tier)]
    assert rows == sorted(
        (f.path, f.hash, f.size, f.mtime_ns, f.mode) for f in snap.files
    )


def test_a_materialised_repo_with_tags_and_remote_refs_republishes_nothing(
    published: Path, tmp_path: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    src = tmp_path / "src"
    git(src, "tag", "v1")
    git(src, "update-ref", "refs/remotes/origin/main", "HEAD")
    snap = store.snapshot(None)
    assert snap is not None
    work, tier = tmp_path / "dst", tmp_path / "dst-tier"
    materialise(snap, work, tier, store)

    again = publish(work, tier, store, base=snap, producer=Producer("run"))
    assert (again.version, again.written) == (snap.header.version, False)


def test_refs_absent_from_the_bundle_are_pruned(
    published: Path, tmp_path: Path, store: HttpStore
) -> None:
    snap = store.snapshot(None)
    assert snap is not None
    work = tmp_path / "dst"
    work.mkdir()
    git(work, "init", "-q", "-b", "other")
    put(work, "x.txt", b"x", 1_600_000_000)
    git(work, "add", "x.txt")
    git(work, "commit", "-qm", "old")
    git(work, "tag", "stale")

    materialise(snap, work, tmp_path / "dst-tier", store)
    refs = git(work, "for-each-ref", "--format=%(refname)").splitlines()
    assert sorted(refs) == ["refs/heads/main", "refs/pypsa-app/anchor-1"]


def test_a_detached_head_off_every_branch_is_restored(
    tmp_path: Path, store: HttpStore
) -> None:
    """A pinned workflow checkout is detached at a commit no bundled ref names."""
    src = tmp_path / "src"
    src.mkdir()
    git(src, "init", "-q", "-b", "main")
    put(src, "config.yaml", b"scenario: a\n", 1_600_000_001)
    git(src, "add", "config.yaml")
    git(src, "commit", "-qm", "init")
    git(src, "checkout", "-q", "--detach")
    git(src, "branch", "-D", "main")
    publish(src, tmp_path / "src-tier", store, base=None, producer=Producer("run"))
    snap = store.snapshot(None)
    assert snap is not None

    work = tmp_path / "dst"
    work.mkdir()
    materialise(snap, work, tmp_path / "dst-tier", store)

    assert git(work, "rev-parse", "HEAD") == git(src, "rev-parse", "HEAD")
    assert git(work, "branch", "--show-current") == ""


class CountingStore:
    """A store that counts the blobs it serves."""

    def __init__(self, inner: HttpStore) -> None:
        self.inner = inner
        self.fetches: list[str] = []

    def fetch(self, digest: str, dest: Path) -> None:
        self.fetches.append(digest)
        self.inner.fetch(digest, dest)


def _first(published: Path, tmp_path: Path, store: HttpStore):
    snap = store.snapshot(None)
    assert snap is not None
    work, tier = tmp_path / "dst", tmp_path / "dst-tier"
    materialise(snap, work, tier, store)
    return snap, work, tier


def test_a_second_materialise_places_and_fetches_nothing(
    published: Path, tmp_path: Path, store: HttpStore
) -> None:
    snap, work, tier = _first(published, tmp_path, store)
    counting = CountingStore(store)
    before = {p: (work / p).lstat().st_ino for p in ("results/net.nc", "config.yaml")}
    result = materialise(snap, work, tier, counting)  # type: ignore[arg-type]
    assert counting.fetches == []
    assert (result.linked, result.copied, result.fetched) == (0, 0, 0)
    assert result.kept == len(snap.files)
    assert before == {
        p: (work / p).lstat().st_ino for p in ("results/net.nc", "config.yaml")
    }


def test_a_changed_row_is_replaced_alone(
    published: Path, tmp_path: Path, store: HttpStore
) -> None:
    snap, work, tier = _first(published, tmp_path, store)
    net = work / "results/net.nc"
    net.unlink()
    net.write_bytes(b"local edit")
    counting = CountingStore(store)
    result = materialise(snap, work, tier, counting)  # type: ignore[arg-type]
    assert net.is_symlink()
    assert net.read_bytes() == b"network bytes"
    assert (result.linked, result.copied) == (1, 0)
    assert result.kept == len(snap.files) - 1
    assert counting.fetches == []


def test_a_newer_mtime_with_the_same_hash_is_not_kept(
    published: Path, tmp_path: Path, store: HttpStore
) -> None:
    first, work, tier = _first(published, tmp_path, store)
    for rel in ("results/net.nc", "config.yaml"):
        os.utime(published / rel, ns=(1_700_000_000 * SECOND,) * 2)
    publish(
        published, tmp_path / "src-tier", store, base=first, producer=Producer("run")
    )
    second = store.snapshot(None)
    assert second is not None
    result = materialise(second, work, tier, store)
    for rel in ("results/net.nc", "config.yaml"):
        assert (work / rel).lstat().st_mtime_ns == 1_700_000_000 * SECOND
    assert result.kept == len(second.files) - 2


def test_a_matching_file_on_disk_is_adopted_without_a_fetch(
    published: Path, tmp_path: Path, store: HttpStore
) -> None:
    snap = store.snapshot(None)
    assert snap is not None
    work, tier = tmp_path / "dst", tmp_path / "dst-tier"
    put(work, "results/net.nc", b"network bytes", 1_500_000_000)
    inode = (work / "results/net.nc").stat().st_ino
    counting = CountingStore(store)
    result = materialise(snap, work, tier, counting)  # type: ignore[arg-type]
    digest = sha(b"network bytes")
    assert digest not in counting.fetches
    assert result.adopted == 1
    blob = tier / "objects" / digest[:2] / digest
    assert blob.stat().st_ino == inode
    assert blob.stat().st_mtime_ns == 1_500_000_000 * SECOND
    assert (work / "results/net.nc").is_symlink()
    assert (work / "results/net.nc").read_bytes() == b"network bytes"


def test_a_lazy_row_is_a_dangling_link_that_walk_carries_forward(
    published: Path, tmp_path: Path, store: HttpStore
) -> None:
    snap = store.snapshot(None)
    assert snap is not None
    work, tier = tmp_path / "dst", tmp_path / "dst-tier"
    counting = CountingStore(store)
    materialise(
        snap,
        work,
        tier,
        counting,  # type: ignore[arg-type]
        lazy=lambda row: row.path == "results/net.nc",
    )
    digest = sha(b"network bytes")
    assert digest not in counting.fetches
    net = work / "results/net.nc"
    assert net.is_symlink()
    assert not net.exists()
    assert net.lstat().st_mtime_ns == 1_600_000_003 * SECOND
    rows = {w.path: w for w in walk(work, tier)}
    assert rows["results/net.nc"].hash == digest
    assert rows["results/net.nc"].size == len(b"network bytes")
    assert rows["results/net.nc"].mtime_ns == 1_600_000_003 * SECOND
    fetch_blob(store, tier, digest, len(b"network bytes"))
    assert net.read_bytes() == b"network bytes"


def test_prune_known_keeps_an_unknown_file_and_drops_a_known_one(
    published: Path, tmp_path: Path, store: HttpStore
) -> None:
    snap, work, tier = _first(published, tmp_path, store)
    put(work, "extra/known.txt", b"known", 1_500_000_001)
    walk(work, tier)
    put(work, "mirror/cutout.nc", b"old mirror", 1_500_000_000)
    put(work, "extra/late.txt", b"late", 1_500_000_002)
    materialise(snap, work, tier, store, prune="known")
    assert (work / "mirror/cutout.nc").read_bytes() == b"old mirror"
    assert (work / "extra/late.txt").exists()
    assert not (work / "extra/known.txt").exists()
    assert (
        "mirror/cutout.nc"
        not in json.loads((work / ".pypsa-app/state/walk.json").read_text())["entries"]
    )


def _publish_executables(tmp_path: Path, store: HttpStore, n: int = 5) -> Path:
    src = tmp_path / "exe-src"
    src.mkdir()
    for i in range(n):
        put(src, f"bin/run{i}.sh", b"#!/bin/sh\n", 1_600_000_001, mode=0o755)
    publish(src, tmp_path / "exe-tier", store, base=None, producer=Producer("run"))
    return src


def test_executable_copies_of_one_blob_share_an_inode(
    tmp_path: Path, store: HttpStore
) -> None:
    _publish_executables(tmp_path, store)
    snap = store.snapshot(None)
    assert snap is not None
    work, tier = tmp_path / "dst", tmp_path / "dst-tier"

    materialise(snap, work, tier, store)

    paths = [work / f"bin/run{i}.sh" for i in range(5)]
    assert {p.lstat().st_ino for p in paths} == {paths[0].lstat().st_ino}
    for p in paths:
        assert p.lstat().st_nlink == 5
        assert p.stat().st_mode & 0o777 == 0o755
        assert p.read_bytes() == b"#!/bin/sh\n"
        assert p.stat().st_mtime_ns == 1_600_000_001 * SECOND

    result = materialise(snap, work, tier, store)
    assert result.kept == 5
    assert {p.lstat().st_ino for p in paths} == {paths[0].lstat().st_ino}
    assert paths[0].lstat().st_nlink == 5


def test_executable_copies_fall_back_to_copying_when_linking_fails(
    tmp_path: Path, store: HttpStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _publish_executables(tmp_path, store, 3)
    snap = store.snapshot(None)
    assert snap is not None
    work, tier = tmp_path / "dst", tmp_path / "dst-tier"

    def refuse(*_a: object, **_k: object) -> None:
        raise OSError(18, "cross-device")

    monkeypatch.setattr(os, "link", refuse)
    materialise(snap, work, tier, store)

    for i in range(3):
        p = work / f"bin/run{i}.sh"
        assert p.lstat().st_nlink == 1
        assert p.read_bytes() == b"#!/bin/sh\n"
        assert p.stat().st_mode & 0o777 == 0o755


def _two_versions(
    tmp_path: Path, store: HttpStore, files: dict[str, bytes]
) -> tuple[Path, Path, Path, object]:
    """Publish `files` as a first version, materialise it with the registered
    arguments, and return the source, workdir, tier and first snapshot."""
    src = tmp_path / "src"
    for rel, data in files.items():
        put(src, rel, data, 1_600_000_001)
    publish(src, tmp_path / "src-tier", store, base=None, producer=Producer("run"))
    first = store.snapshot(None)
    assert first is not None
    work, tier = tmp_path / "dst", tmp_path / "dst-tier"
    materialise(first, work, tier, store, copy_if=lambda _r: True, **REGISTERED)
    return src, work, tier, first


REGISTERED = {"prune": "none", "keep_local": True}


def test_a_registered_file_edited_after_the_walk_survives_settlement(
    tmp_path: Path, store: HttpStore
) -> None:
    src, work, tier, first = _two_versions(
        tmp_path, store, {"config.yaml": b"scenario: a\n"}
    )
    # The run adds a result while the user edits config.yaml.
    put(src, "results/out.csv", b"result", 1_600_000_002)
    publish(src, tmp_path / "src-tier", store, base=first, producer=Producer("run"))
    second = store.snapshot(None)
    assert second is not None
    (work / "config.yaml").write_bytes(b"scenario: edited\n")

    result = materialise(
        second, work, tier, store, copy_if=lambda _r: True, **REGISTERED
    )

    assert (work / "results/out.csv").read_bytes() == b"result"
    assert (work / "config.yaml").read_bytes() == b"scenario: edited\n"
    assert result.skipped == 1


def test_a_registered_file_the_run_dropped_is_not_deleted_locally(
    tmp_path: Path, store: HttpStore
) -> None:
    src, work, tier, first = _two_versions(
        tmp_path, store, {"results/old.csv": b"old", "config.yaml": b"c"}
    )
    (src / "results/old.csv").unlink()
    publish(src, tmp_path / "src-tier", store, base=first, producer=Producer("run"))
    second = store.snapshot(None)
    assert second is not None

    materialise(second, work, tier, store, copy_if=lambda _r: True, **REGISTERED)

    assert (work / "results/old.csv").read_bytes() == b"old"


def test_a_local_file_created_after_the_walk_survives_settlement(
    tmp_path: Path, store: HttpStore
) -> None:
    src, work, tier, first = _two_versions(tmp_path, store, {"config.yaml": b"c"})
    put(src, "results/new.csv", b"remote", 1_600_000_002)
    publish(src, tmp_path / "src-tier", store, base=first, producer=Producer("run"))
    second = store.snapshot(None)
    assert second is not None
    (work / "results").mkdir()
    (work / "results/new.csv").write_bytes(b"user's own")

    result = materialise(
        second, work, tier, store, copy_if=lambda _r: True, **REGISTERED
    )

    assert (work / "results/new.csv").read_bytes() == b"user's own"
    assert result.skipped == 1


def test_a_local_file_with_the_rows_bytes_is_adopted_at_settlement(
    tmp_path: Path, store: HttpStore
) -> None:
    src, work, tier, first = _two_versions(tmp_path, store, {"config.yaml": b"c"})
    put(src, "results/new.csv", b"remote", 1_600_000_002)
    publish(src, tmp_path / "src-tier", store, base=first, producer=Producer("run"))
    second = store.snapshot(None)
    assert second is not None
    put(work, "results/new.csv", b"remote", 1_600_000_009)

    result = materialise(
        second, work, tier, store, copy_if=lambda _r: True, **REGISTERED
    )

    assert (work / "results/new.csv").read_bytes() == b"remote"
    assert result.skipped == 0


def test_a_walked_file_replaced_by_a_directory_survives_settlement(
    tmp_path: Path, store: HttpStore
) -> None:
    src, work, tier, first = _two_versions(
        tmp_path, store, {"results/x": b"x1", "config.yaml": b"c"}
    )
    put(src, "results/x", b"x2", 1_600_000_002)
    publish(src, tmp_path / "src-tier", store, base=first, producer=Producer("run"))
    second = store.snapshot(None)
    assert second is not None
    (work / "results/x").unlink()
    (work / "results/x").mkdir()
    (work / "results/x/user.csv").write_bytes(b"mine")

    materialise(second, work, tier, store, copy_if=lambda _r: True, **REGISTERED)

    assert (work / "results/x/user.csv").read_bytes() == b"mine"


def test_registered_copies_are_not_hardlinked_to_each_other(
    tmp_path: Path, store: HttpStore
) -> None:
    _src, work, _tier, _first = _two_versions(
        tmp_path, store, {"a/__init__.py": b"", "b/__init__.py": b""}
    )

    a, b = work / "a/__init__.py", work / "b/__init__.py"
    assert a.lstat().st_ino != b.lstat().st_ino


def test_a_failed_copy_materialise_leaves_the_users_file_alone(
    tmp_path: Path, store: HttpStore
) -> None:
    work, tier = tmp_path / "dst", tmp_path / "dst-tier"
    put(work, "mine.txt", b"user bytes", 1_600_000_100)
    rows = [
        FileRow("mine.txt", sha(b"user bytes"), 10, 1_600_000_100 * SECOND, 0o644),
        FileRow("zz.txt", sha(b"nowhere"), 7, 1_600_000_101 * SECOND, 0o644),
    ]
    snap = Snapshot(Header(version=1, base_version=0), rows)

    with pytest.raises(StoreError):
        materialise(snap, work, tier, store, copy_if=lambda _row: True)

    st = (work / "mine.txt").stat()
    assert st.st_nlink == 1
    assert st.st_mode & 0o200


def _linked_repo(src: Path, links: dict[str, str]) -> None:
    (src / "config").mkdir(parents=True)
    git(src, "init", "-q", "-b", "main")
    (src / "config/base.yaml").write_text("scenario: a\n")
    for rel, target in links.items():
        (src / rel).symlink_to(target)
    git(src, "add", "config")
    git(src, "commit", "-qm", "init")


def test_a_tracked_relative_symlink_reaches_a_fresh_mirror(
    tmp_path: Path, store: HttpStore
) -> None:
    src = tmp_path / "src"
    _linked_repo(src, {"config/current.yaml": "base.yaml"})
    publish(src, tmp_path / "src-tier", store, base=None, producer=Producer("run"))
    snap = store.snapshot(None)
    assert snap is not None

    mirror = tmp_path / "mirror"
    materialise(snap, mirror, tmp_path / "mirror-tier", store)
    materialise(snap, mirror, tmp_path / "mirror-tier", store)

    assert (mirror / "config/base.yaml").read_text() == "scenario: a\n"
    assert (mirror / "config/current.yaml").readlink().as_posix() == "base.yaml"
    assert (mirror / "config/current.yaml").read_text() == "scenario: a\n"


def test_a_tracked_symlink_leaving_the_workdir_is_not_recreated(
    tmp_path: Path, store: HttpStore
) -> None:
    src = tmp_path / "src"
    _linked_repo(
        src, {"config/up.yaml": "../../outside.yaml", "config/abs.yaml": "/etc/hosts"}
    )
    publish(src, tmp_path / "src-tier", store, base=None, producer=Producer("run"))
    snap = store.snapshot(None)
    assert snap is not None

    mirror = tmp_path / "mirror"
    materialise(snap, mirror, tmp_path / "mirror-tier", store)

    assert not (mirror / "config/up.yaml").is_symlink()
    assert not (mirror / "config/abs.yaml").is_symlink()
