"""Rebuilding a workdir from a published snapshot."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import time
import urllib.request
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import pytest

from runner.plugin.pypsa_app_snapshot import (
    OLD_MTIME_NS,
    BlobMissing,
    EntryRow,
    FileRow,
    Header,
    Snapshot,
    StoreError,
    _side_by_side,
    fetch_blob,
    materialise,
    publish,
    walk,
)
from runner.plugin.pypsa_app_snapshot import _gitbundle as gitbundle
from runner.plugin.pypsa_app_snapshot._materialise import (
    _adopt,
    _place,
    _place_entries,
    _place_links,
)
from runner.plugin.pypsa_app_snapshot._publish import Producer
from runner.plugin.pypsa_app_snapshot._uses import touch_use, use_record
from runner.plugin.pypsa_app_snapshot._walk import (
    hash_file,
    load_state,
    save_state,
    tier_object,
)
from tests.support.fakes.flaky import Reply, answers, refusal
from tests.support.fakes.gate import gate_until_cancelled
from tests.support.git import git as support_git
from tests.support.gitstate import (
    commit_file,
    commit_on_app_ref,
    git_state,
    pinned_clone,
)
from tests.support.snapshot_tree import link_tree
from tests.support.xattr import plant_guest_stat

if TYPE_CHECKING:
    from runner.plugin.pypsa_app_snapshot import HttpStore
    from tests.support.fakes.flaky import FakeClock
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
    assert git(work, "status", "--porcelain", "--untracked-files=no") == ""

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


def test_an_existing_bundle_gets_its_use_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tier = tmp_path / "tier"
    digest = "c" * 64
    bundle = tier_object(tier, digest)
    bundle.parent.mkdir(parents=True)
    bundle.write_bytes(b"bundle")
    old = time.time() - 30 * 86400
    touch_use(tier, digest, old)
    os.utime(use_record(tier, digest), (old, old))

    def restore(workdir: Path, *_a: object) -> None:
        support_git("init", "-q", str(workdir), cwd=workdir.parent)

    monkeypatch.setattr(gitbundle, "restore", restore)

    snap = Snapshot(Header(version=1, base_version=0, bundle_hash=digest), [])
    materialise(snap, tmp_path / "wd", tier, store=None)

    assert use_record(tier, digest).stat().st_mtime > old + 86400


def test_a_tampered_blob_is_refused(
    published: Path, tmp_path: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    snap = store.snapshot(None)
    assert snap is not None
    api.tamper[sha(b"meta")] = b"evil"
    with pytest.raises(StoreError):
        materialise(snap, tmp_path / "dst", tmp_path / "dst-tier", store)


@pytest.mark.parametrize(
    "failure",
    [
        refusal(429, "7"),
        refusal(502),
        ConnectionResetError(),
        Reply(b"me", length=4),
        Reply(b"me", length=4, broken=True),
    ],
    ids=["refused", "5xx", "reset", "short_body", "reset_halfway"],
)
def test_a_download_that_fails_once_succeeds(
    published: Path,
    tmp_path: Path,
    store: HttpStore,
    monkeypatch: pytest.MonkeyPatch,
    clock: FakeClock,
    failure: object,
) -> None:
    real = urllib.request.urlopen
    calls = answers(monkeypatch, failure, real)
    dest = tmp_path / "out"

    store.fetch(sha(b"meta"), dest)

    assert dest.read_bytes() == b"meta"
    assert [c.full_url for c in calls] == [calls[0].full_url] * 2
    assert clock.sleeps == ([7] if getattr(failure, "code", None) == 429 else [1])


@pytest.mark.parametrize("wrong", ["missing", "tampered"])
def test_a_download_no_retry_can_mend_makes_one_call(
    published: Path,
    tmp_path: Path,
    store: HttpStore,
    api: FakeStoreApi,
    monkeypatch: pytest.MonkeyPatch,
    clock: FakeClock,
    wrong: str,
) -> None:
    digest = sha(b"meta" if wrong == "tampered" else b"absent")
    api.tamper[digest] = b"evil"
    calls = answers(monkeypatch, urllib.request.urlopen)

    with pytest.raises(StoreError):
        fetch_blob(store, tmp_path / "dst-tier", digest, None)

    assert len(calls) == 1


def test_a_missing_blob_stops_the_downloads_still_queued(
    tmp_path: Path,
    store: HttpStore,
    api: FakeStoreApi,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    src, work = tmp_path / "many", tmp_path / "dst"
    src.mkdir()
    work.mkdir()
    for i in range(40):
        put(src, f"f{i:02}.txt", b"%02d" % i, 1_600_000_000)
    publish(src, tmp_path / "st", store, base=None, producer=Producer("run"))
    snap = store.snapshot(None)
    assert snap is not None
    api.blobs.pop(snap.files[0].hash)
    real = store.fetch
    fetched: list[str] = []
    cancelled = gate_until_cancelled(monkeypatch, _side_by_side)

    def fetch(digest: str, dest: Path) -> None:
        fetched.append(digest)
        if digest != snap.files[0].hash:
            cancelled.wait(10)
        real(digest, dest)

    monkeypatch.setattr(store, "fetch", fetch)

    with pytest.raises(BlobMissing, match=r"for f00\.txt is not in the site tier"):
        materialise(snap, work, tmp_path / "dst-tier", store, jobs=2)

    # Two in flight and the one the failed fetcher picked up before the cancel.
    assert len(fetched) <= 3


@pytest.mark.skipif(not Path("/dev/full").exists(), reason="/dev/full is Linux only")
def test_a_full_disk_fails_a_download_at_once(
    published: Path,
    tmp_path: Path,
    store: HttpStore,
    monkeypatch: pytest.MonkeyPatch,
    clock: FakeClock,
) -> None:
    calls = answers(monkeypatch, urllib.request.urlopen)

    with pytest.raises(StoreError, match="No space left"):
        store.fetch(sha(b"meta"), Path("/dev/full"))

    assert len(calls) == 1


def test_materialise_then_walk_equals_the_snapshot(
    published: Path, tmp_path: Path, store: HttpStore
) -> None:
    snap = store.snapshot(None)
    assert snap is not None
    work, tier = tmp_path / "dst", tmp_path / "dst-tier"
    materialise(snap, work, tier, store)

    rows = [
        (w.path, w.hash, w.size, w.mtime_ns, w.mode) for w in walk(work, tier).files
    ]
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

    def fetch_to_tier(self, tier: Path, digest: str, size: int | None) -> None:
        self.fetches.append(digest)
        self.inner.fetch_to_tier(tier, digest, size)


def _first(published: Path, tmp_path: Path, store: HttpStore):
    snap = store.snapshot(None)
    assert snap is not None
    work, tier = tmp_path / "dst", tmp_path / "dst-tier"
    materialise(snap, work, tier, store)
    return snap, work, tier


def test_a_prune_leaves_a_nested_git_in_place(
    published: Path, tmp_path: Path, store: HttpStore
) -> None:
    snap, work, tier = _first(published, tmp_path, store)
    put(work, "results/.git/config", b"nested", 1_600_000_100)
    put(work, "results/stale.txt", b"stale", 1_600_000_101)

    materialise(snap, work, tier, store)

    assert not (work / "results/stale.txt").exists()
    assert (work / "results/.git/config").read_bytes() == b"nested"


@pytest.mark.parametrize("prune", ["all", "known"])
@pytest.mark.parametrize("in_snapshot", [True, False], ids=["folder-row", "no-row"])
def test_a_folder_left_with_only_a_nested_git_walks_as_the_snapshot_has_it(
    published: Path,
    tmp_path: Path,
    store: HttpStore,
    prune: Literal["all", "known"],
    *,
    in_snapshot: bool,
) -> None:
    snap, work, tier = _first(published, tmp_path, store)
    put(work, "lib/foo/.git/HEAD", b"ref", 1_600_000_100)
    put(work, "lib/foo/a.py", b"a", 1_600_000_101)
    walk(work, tier)
    if in_snapshot:
        row = EntryRow("lib/foo", "dir", None, None, None)
        snap = replace(snap, entries=[*snap.entries, row])

    materialise(snap, work, tier, store, prune=prune)

    walked = walk(work, tier).entries
    assert [e.path for e in walked] == [e.path for e in snap.entries]


def test_a_second_materialise_places_and_fetches_nothing(
    published: Path, tmp_path: Path, store: HttpStore
) -> None:
    snap, work, tier = _first(published, tmp_path, store)
    counting = CountingStore(store)
    before = {p: (work / p).lstat().st_ino for p in ("results/net.nc", "config.yaml")}
    result = materialise(snap, work, tier, counting)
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
    result = materialise(snap, work, tier, counting)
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
    result = materialise(snap, work, tier, counting)
    digest = sha(b"network bytes")
    assert digest not in counting.fetches
    assert result.adopted == 1
    blob = tier / "objects" / digest[:2] / digest
    assert blob.stat().st_ino != inode
    assert stat.S_IMODE(blob.stat().st_mode) == 0o444
    assert blob.stat().st_mtime_ns == 1_500_000_000 * SECOND
    assert (work / "results/net.nc").is_symlink()
    assert (work / "results/net.nc").read_bytes() == b"network bytes"


def test_adoption_leaves_the_users_file_alone_and_the_blob_immutable(
    published: Path, tmp_path: Path, store: HttpStore
) -> None:
    snap = store.snapshot(None)
    assert snap is not None
    work, tier = tmp_path / "dst", tmp_path / "dst-tier"
    put(work, "config.yaml", b"user bytes", 1_500_000_000)
    put(work, "results/net.nc", b"network bytes", 1_500_000_000)
    src = work / "results/net.nc"
    src.chmod(0o640)
    row = next(r for r in snap.files if r.path == "results/net.nc")
    from runner.plugin.pypsa_app_snapshot._materialise import _adopt

    assert _adopt(row, work, tier)
    assert stat.S_IMODE(src.stat().st_mode) == 0o640
    blob = tier / "objects" / row.hash[:2] / row.hash
    src.write_bytes(b"changed")
    assert hash_file(blob) == row.hash
    src.write_bytes(b"network bytes")
    assert _adopt(row, work, tier)  # existing blob still counts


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
        counting,
        lazy=lambda row: row.path == "results/net.nc",
    )
    digest = sha(b"network bytes")
    assert digest not in counting.fetches
    net = work / "results/net.nc"
    assert net.is_symlink()
    assert not net.exists()
    assert net.lstat().st_mtime_ns == 1_600_000_003 * SECOND
    rows = {w.path: w for w in walk(work, tier).files}
    assert rows["results/net.nc"].hash == digest
    assert rows["results/net.nc"].size == len(b"network bytes")
    assert rows["results/net.nc"].mtime_ns == 1_600_000_003 * SECOND
    assert not use_record(tier, digest).exists()
    fetch_blob(store, tier, digest, len(b"network bytes"))
    assert net.read_bytes() == b"network bytes"


def test_fetching_and_placing_a_blob_record_its_use(
    published: Path, tmp_path: Path, store: HttpStore
) -> None:
    snap = store.snapshot(None)
    assert snap is not None
    [row] = [f for f in snap.files if f.path == "results/net.nc"]
    tier = tmp_path / "dst-tier"

    fetch_blob(store, tier, row.hash, row.size)
    assert use_record(tier, row.hash).exists()

    use_record(tier, row.hash).unlink()
    _place(row, tmp_path / "dst", tier, copy=False)
    assert use_record(tier, row.hash).exists()


def test_a_link_to_a_lazy_row_survives_the_next_walk(
    published: Path, tmp_path: Path, store: HttpStore
) -> None:
    snap = store.snapshot(None)
    assert snap is not None
    work, tier = tmp_path / "dst", tmp_path / "dst-tier"
    materialise(snap, work, tier, store, lazy=lambda row: row.path == "results/net.nc")
    (work / "latest.nc").symlink_to("results/net.nc")
    result = walk(work, tier)
    assert [s.path for s in result.skipped] == []
    assert (
        EntryRow(
            "latest.nc",
            "link",
            "results/net.nc",
            (work / "latest.nc").lstat().st_mtime_ns,
            None,
        )
        in result.entries
    )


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


@pytest.mark.parametrize("guest", [False, True])
def test_prune_known_replaces_an_outside_link_above_a_row(
    published: Path, tmp_path: Path, store: HttpStore, *, guest: bool
) -> None:
    snap = store.snapshot(None)
    assert snap is not None
    row = next(r for r in snap.files if "/" in r.path)
    folder = row.path.split("/")[0]
    work, tier, outside = tmp_path / "dst", tmp_path / "dst-tier", tmp_path / "outside"
    work.mkdir()
    outside.mkdir()
    if guest:
        (work / folder).write_text(str(outside))
        plant_guest_stat(work / folder, uid=1000, gid=1000, mode=0o120777)
    else:
        (work / folder).symlink_to(outside)
    walk(work, tier)

    materialise(snap, work, tier, store, prune="known")

    assert (work / folder).is_dir()
    assert not (work / folder).is_symlink()
    assert (work / row.path).exists()
    assert list(outside.iterdir()) == []


def _publish_executables(tmp_path: Path, store: HttpStore, n: int = 5) -> Path:
    src = tmp_path / "exe-src"
    src.mkdir()
    for i in range(n):
        put(src, f"bin/run{i}.sh", b"#!/bin/sh\n", 1_600_000_001, mode=0o755)
    publish(src, tmp_path / "exe-tier", store, base=None, producer=Producer("run"))
    return src


def test_executable_copies_of_one_blob_each_get_their_own_inode(
    tmp_path: Path, store: HttpStore
) -> None:
    _publish_executables(tmp_path, store)
    snap = store.snapshot(None)
    assert snap is not None
    work, tier = tmp_path / "dst", tmp_path / "dst-tier"

    materialise(snap, work, tier, store)

    paths = [work / f"bin/run{i}.sh" for i in range(5)]
    assert len({p.lstat().st_ino for p in paths}) == 5
    for p in paths:
        assert p.lstat().st_nlink == 1
        assert p.stat().st_mode & 0o777 == 0o755
        assert p.read_bytes() == b"#!/bin/sh\n"
        assert p.stat().st_mtime_ns == 1_600_000_001 * SECOND

    assert materialise(snap, work, tier, store).kept == 5

    # An in-place write to one leaves its twins.
    with paths[0].open("w") as f:
        f.write("changed\n")
    assert paths[1].read_bytes() == b"#!/bin/sh\n"


def test_a_workdir_that_already_shares_an_inode_is_split_again(
    tmp_path: Path, store: HttpStore
) -> None:
    _publish_executables(tmp_path, store, 2)
    snap = store.snapshot(None)
    assert snap is not None
    work, tier = tmp_path / "dst", tmp_path / "dst-tier"
    materialise(snap, work, tier, store)
    (work / "bin/run1.sh").unlink()
    os.link(work / "bin/run0.sh", work / "bin/run1.sh")
    # The legacy state recorded the shared inode for both paths.
    written_ns, entries = load_state(work)
    shared = entries["bin/run0.sh"]
    entries["bin/run1.sh"] = [*shared[:3], entries["bin/run1.sh"][3]]
    save_state(work, written_ns, entries)

    result = materialise(snap, work, tier, store)

    assert result.kept < 2
    for i in range(2):
        assert (work / f"bin/run{i}.sh").lstat().st_nlink == 1


def _two_versions(
    tmp_path: Path, store: HttpStore, files: dict[str, bytes]
) -> tuple[Path, Path, Path, object]:
    """Publish `files` as a first version, materialise it keeping local
    edits, and return the source, workdir, tier and first snapshot."""
    src = tmp_path / "src"
    for rel, data in files.items():
        put(src, rel, data, 1_600_000_001)
    publish(src, tmp_path / "src-tier", store, base=None, producer=Producer("run"))
    first = store.snapshot(None)
    assert first is not None
    work, tier = tmp_path / "dst", tmp_path / "dst-tier"
    materialise(first, work, tier, store, **KEEP_EDITS)
    return src, work, tier, first


KEEP_EDITS = {"prune": "known", "keep_local": True}


def test_a_file_edited_after_the_walk_survives_settlement(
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
    (work / "config.yaml").unlink()
    (work / "config.yaml").write_bytes(b"scenario: edited\n")

    result = materialise(second, work, tier, store, **KEEP_EDITS)

    assert (work / "results/out.csv").read_bytes() == b"result"
    assert (work / "config.yaml").read_bytes() == b"scenario: edited\n"
    assert result.skipped == 1


@pytest.mark.parametrize("path", ["results/net.nc", "results/gone.nc", "alias"])
def test_finishing_a_rebuild_keeps_an_upload_made_meanwhile(
    tmp_path: Path, store: HttpStore, path: str
) -> None:
    """At a file of both versions, one the second dropped and a link."""
    src, work, tier = tmp_path / "src", tmp_path / "dst", tmp_path / "dst-tier"
    for rel in ("results/net.nc", "results/gone.nc"):
        put(src, rel, rel.encode(), 1_600_000_001)
    (src / "alias").symlink_to("results")
    publish(src, tmp_path / "src-tier", store, base=None, producer=Producer("run"))
    first = store.snapshot(None)
    assert first is not None
    materialise(first, work, tier, store)
    (src / "results/gone.nc").unlink()
    put(src, "results/net.nc", b"second", 1_600_000_002)
    publish(src, tmp_path / "src-tier", store, base=first, producer=Producer("run"))
    second = store.snapshot(None)
    assert second is not None
    # An upload is a link to its blob in the tier.
    blob = tier_object(tier, sha(b"upload"))
    blob.parent.mkdir(parents=True, exist_ok=True)
    blob.write_bytes(b"upload")
    (work / path).unlink()
    (work / path).symlink_to(os.path.relpath(blob, (work / path).parent))

    materialise(second, work, tier, store, prune="known", keep_local=True)

    assert (work / path).read_bytes() == b"upload"
    if path != "results/net.nc":
        assert (work / "results/net.nc").read_bytes() == b"second"


def test_finishing_a_rebuild_keeps_a_file_where_the_snapshot_has_a_folder(
    tmp_path: Path, store: HttpStore
) -> None:
    src, work, tier = tmp_path / "src", tmp_path / "dst", tmp_path / "dst-tier"
    put(src, "a", b"first", 1_600_000_001)
    publish(src, tmp_path / "src-tier", store, base=None, producer=Producer("run"))
    first = store.snapshot(None)
    assert first is not None
    materialise(first, work, tier, store)
    (src / "a").unlink()
    put(src, "a/b", b"second", 1_600_000_002)
    (src / "a/empty").mkdir()
    (src / "a/link").symlink_to("b")
    put(src, "z", b"second", 1_600_000_002)
    publish(src, tmp_path / "src-tier", store, base=first, producer=Producer("run"))
    second = store.snapshot(None)
    assert second is not None
    (work / "a").unlink()
    put(work, "a", b"edited meanwhile", 1_600_000_003)

    result = materialise(second, work, tier, store, prune="known", keep_local=True)

    assert (work / "a").read_bytes() == b"edited meanwhile"
    assert (work / "z").read_bytes() == b"second"
    assert result.refused == ()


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

    result = materialise(second, work, tier, store, **KEEP_EDITS)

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

    result = materialise(second, work, tier, store, **KEEP_EDITS)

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

    materialise(second, work, tier, store, **KEEP_EDITS)

    assert (work / "results/x/user.csv").read_bytes() == b"mine"


def test_a_failed_copy_materialise_leaves_the_users_file_alone(
    tmp_path: Path, store: HttpStore
) -> None:
    work, tier = tmp_path / "dst", tmp_path / "dst-tier"
    put(work, "mine.txt", b"user bytes", 1_600_000_100)
    rows = [
        FileRow(
            "mine.txt",
            sha(b"user bytes"),
            10,
            1_600_000_100 * SECOND,
            0o644,
            tracked=True,
        ),
        FileRow(
            "zz.txt", sha(b"nowhere"), 7, 1_600_000_101 * SECOND, 0o644, tracked=True
        ),
    ]
    snap = Snapshot(Header(version=1, base_version=0), rows)

    with pytest.raises(StoreError):
        materialise(snap, work, tier, store)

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


def test_no_tracked_link_is_placed_inside_git(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()

    _place_links(tmp_path, {"a": ".git", "a/planted": "../evil"}, set())

    assert list((tmp_path / ".git").iterdir()) == []


def _publish_entries(tmp_path: Path, store: HttpStore) -> Path:
    src = tmp_path / "src"
    src.mkdir()
    link_tree(src, tmp_path, file_mtime_ns=1_600_000_001 * SECOND)
    publish(src, tmp_path / "src-tier", store, base=None, producer=Producer("run"))
    return src


def test_a_round_trip_rebuilds_folders_and_in_tree_links(
    tmp_path: Path, store: HttpStore
) -> None:
    _publish_entries(tmp_path, store)
    snap = store.snapshot(None)
    assert snap is not None
    work, tier = tmp_path / "dst", tmp_path / "dst-tier"

    done = materialise(snap, work, tier, store)

    assert done.refused == ()
    assert (work / "results/plots").is_dir()
    assert str((work / "latest").readlink()) == "results/2026-12-01"
    assert (work / "latest/a.csv").read_bytes() == b"a"
    assert str((work / "abs").readlink()) == "results/2026-12-01/a.csv"
    assert (work / "abs").resolve() == (work / "results/2026-12-01/a.csv").resolve()
    for gone in ("out", "dangling", "pipe"):
        assert not (work / gone).is_symlink()
        assert not (work / gone).exists()


def _outside(work: Path, rel: str) -> bool:
    real = Path(os.path.realpath(work / rel))
    return not real.is_relative_to(Path(os.path.realpath(work)))


def test_a_dotdot_after_a_placed_link_is_refused(tmp_path: Path) -> None:
    work = tmp_path / "work"
    (work / "real").mkdir(parents=True)
    (tmp_path / "secret").write_text("s")
    rows = [
        EntryRow("a/b/c", "link", "../../real", None, None),
        EntryRow("leak", "link", "a/b/c/../../secret", None, None),
    ]

    _, refused = _place_entries(rows, work, tmp_path / "tier")

    assert refused == ["leak"]
    assert not (work / "leak").is_symlink()
    assert not _outside(work, "a/b/c")


def test_a_row_beneath_a_placed_link_is_refused(tmp_path: Path) -> None:
    work = tmp_path / "A"
    (work / "x").mkdir(parents=True)
    (tmp_path / "B").mkdir()
    rows = [
        EntryRow("d/alias", "link", "../x", None, None),
        EntryRow("d/alias/child", "dir", None, None, 0o777),
        EntryRow("d/alias/l", "link", "../y", None, None),
    ]

    _, refused = _place_entries(rows, work, tmp_path / "tier")

    # Folders go first, so the link finds the folder holding its children.
    assert refused == ["d/alias"]
    assert not (work / "x" / "child").exists()
    assert not (work / "x" / "l").is_symlink()


def test_a_link_over_a_folder_holding_excluded_state_is_refused(
    tmp_path: Path,
) -> None:
    work = tmp_path / "work"
    (work / "results").mkdir(parents=True)
    state = work / ".pypsa-app" / "state" / "walk.json"
    state.parent.mkdir(parents=True)
    state.write_text("{}")

    _, refused = _place_entries(
        [EntryRow(".pypsa-app", "link", "results", None, None)],
        work,
        tmp_path / "tier",
    )

    assert refused == [".pypsa-app"]
    assert state.exists()


def test_a_link_over_a_folder_with_kept_contents_is_refused(tmp_path: Path) -> None:
    work = tmp_path / "work"
    (work / "results").mkdir(parents=True)
    (work / "d").mkdir()
    (work / "d" / "untracked.txt").write_text("u")
    (work / "e").mkdir()

    _, refused = _place_entries(
        [
            EntryRow("d", "link", "results", None, None),
            EntryRow("e", "link", "results", None, None),
        ],
        work,
        tmp_path / "tier",
    )

    assert refused == ["d"]
    assert (work / "d" / "untracked.txt").exists()
    assert (work / "e").is_symlink()


def test_a_link_through_a_retargeted_link_is_placed(tmp_path: Path) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    blob = tier / "objects" / "ab" / "abcd"
    blob.parent.mkdir(parents=True)
    blob.write_text("a")
    (work / "data").mkdir(parents=True)
    (work / "data" / "f.txt").write_text("f")
    (work / "a.txt").symlink_to(blob)
    (work / "z").symlink_to("a.txt")

    _, refused = _place_entries(
        [
            EntryRow("alias", "link", "z/f.txt", None, None),
            EntryRow("z", "link", "data", None, None),
        ],
        work,
        tier,
    )

    assert refused == []
    assert (work / "alias").read_text() == "f"


def test_a_link_to_a_folder_replacing_an_outside_link_is_placed(
    tmp_path: Path,
) -> None:
    work, outside = tmp_path / "work", tmp_path / "outside"
    work.mkdir()
    outside.mkdir()
    (work / "z").symlink_to(outside)
    rows = [
        EntryRow("a", "link", "z", None, None),
        EntryRow("z", "dir", None, None, None),
    ]

    _, refused = _place_entries(rows, work, tmp_path / "tier")

    assert refused == []
    assert (work / "a").is_symlink()
    assert (work / "z").is_dir()
    assert not (work / "z").is_symlink()


def test_a_link_through_an_outside_alias_is_refused(tmp_path: Path) -> None:
    work = tmp_path / "work"
    work.mkdir()
    (tmp_path / "secret.txt").write_text("s")
    (work / "alias").symlink_to(tmp_path / "secret.txt")
    (work / "local").symlink_to("../secret.txt")
    rows = [
        EntryRow("l", "link", "alias", None, None),
        EntryRow("x", "link", "local", None, None),
    ]

    _, refused = _place_entries(rows, work, tmp_path / "tier")

    assert refused == ["l", "x"]
    assert not (work / "l").is_symlink()
    assert not (work / "x").is_symlink()


def test_a_link_to_a_tier_blob_is_placed(tmp_path: Path) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    blob = tier / "objects" / "ab" / "abcd"
    blob.parent.mkdir(parents=True)
    blob.write_text("a")
    work.mkdir()
    (work / "a.txt").symlink_to(blob)

    _, refused = _place_entries(
        [EntryRow("l", "link", "a.txt", None, None)], work, tier
    )

    assert refused == []
    assert (work / "l").read_text() == "a"


def test_a_fifo_at_a_link_path_is_refused_not_raised(tmp_path: Path) -> None:
    work = tmp_path / "work"
    (work / "t").mkdir(parents=True)
    os.mkfifo(work / "l")

    _, refused = _place_entries(
        [EntryRow("l", "link", "t", None, None)], work, tmp_path / "tier"
    )

    assert refused == ["l"]
    assert stat.S_ISFIFO((work / "l").lstat().st_mode)


def test_a_tampered_adopt_source_leaves_no_tier_object(tmp_path: Path) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    work.mkdir()
    (work / "f").write_bytes(b"tampered")
    row = FileRow("f", sha(b"genuine"), len(b"tampered"), None, None)

    assert not _adopt(row, work, tier)
    assert not any(p.is_file() for p in tier.rglob("*"))


def test_a_refused_entry_leaves_the_marker_unwritten(
    tmp_path: Path, store: HttpStore
) -> None:
    _publish_entries(tmp_path, store)
    snap = store.snapshot(None)
    assert snap is not None
    bad = EntryRow("evil", "link", "../outside.txt", None, None)
    work, tier = tmp_path / "dst", tmp_path / "dst-tier"

    done = materialise(replace(snap, entries=[*snap.entries, bad]), work, tier, store)

    assert done.refused == ("evil",)
    assert not (work / "evil").is_symlink()
    assert (work / "latest").is_symlink()
    assert not (work / ".pypsa-app/state/snapshot.json").exists()
    clean = materialise(snap, work, tier, store)
    assert clean.refused == ()
    assert (work / ".pypsa-app/state/snapshot.json").exists()


def test_a_link_to_a_lazy_file_row_is_placed_and_the_marker_written(
    published: Path, tmp_path: Path, store: HttpStore
) -> None:
    snap = store.snapshot(None)
    assert snap is not None
    entry = EntryRow("latest.nc", "link", "results/net.nc", None, None)
    work, tier = tmp_path / "dst", tmp_path / "dst-tier"

    done = materialise(
        replace(snap, entries=[*snap.entries, entry]),
        work,
        tier,
        store,
        lazy=lambda row: row.path == "results/net.nc",
    )

    assert done.refused == ()
    assert (work / "latest.nc").is_symlink()
    assert not (work / "latest.nc").exists()
    assert (work / ".pypsa-app/state/snapshot.json").exists()


@pytest.mark.parametrize("prune", ["all", "known"])
def test_a_later_version_without_the_folder_or_link_removes_them(
    tmp_path: Path, store: HttpStore, prune: Literal["all", "known"]
) -> None:
    _publish_entries(tmp_path, store)
    snap = store.snapshot(None)
    assert snap is not None
    work, tier = tmp_path / "dst", tmp_path / "dst-tier"
    materialise(snap, work, tier, store)

    later = replace(snap, entries=[e for e in snap.entries if e.path == "abs"])
    materialise(later, work, tier, store, prune=prune)

    assert not (work / "results/plots").exists()
    assert not (work / "latest").is_symlink()
    assert str((work / "abs").readlink()) == "results/2026-12-01/a.csv"
    other = json.loads((work / ".pypsa-app/state/walk.json").read_text())["other"]
    assert set(other) == {"abs"}


def test_a_changed_link_target_is_replaced_and_an_unchanged_one_kept(
    tmp_path: Path, store: HttpStore
) -> None:
    _publish_entries(tmp_path, store)
    snap = store.snapshot(None)
    assert snap is not None
    work, tier = tmp_path / "dst", tmp_path / "dst-tier"
    materialise(snap, work, tier, store)
    (work / "results/other").mkdir()
    moved = [
        replace(e, target="results/other") if e.path == "latest" else e
        for e in snap.entries
    ]

    materialise(replace(snap, entries=moved), work, tier, store)

    assert str((work / "latest").readlink()) == "results/other"


def test_a_file_where_a_folder_belongs_is_replaced(
    tmp_path: Path, store: HttpStore
) -> None:
    _publish_entries(tmp_path, store)
    snap = store.snapshot(None)
    assert snap is not None
    work, tier = tmp_path / "dst", tmp_path / "dst-tier"
    (work / "results").mkdir(parents=True)
    (work / "results/plots").write_text("in the way")

    materialise(snap, work, tier, store)

    assert (work / "results/plots").is_dir()


def test_an_old_snapshot_without_entries_materialises_as_before(
    published: Path, tmp_path: Path, store: HttpStore
) -> None:
    snap, work, _tier = _first(published, tmp_path, store)

    assert snap.entries == []
    assert json.loads((work / ".pypsa-app/state/walk.json").read_text())["other"] == {}


def test_an_entry_under_a_link_to_a_file_is_refused(tmp_path: Path) -> None:
    workdir, tier = tmp_path / "work", tmp_path / "tier"
    workdir.mkdir()
    (tier / "objects" / "aa").mkdir(parents=True)
    (tier / "objects" / "aa" / "blob").write_text("x")
    (workdir / "d").symlink_to(tier / "objects" / "aa" / "blob")

    _, refused = _place_entries(
        [EntryRow("d/empty", "dir", None, None, None)], workdir, tier
    )

    assert refused == ["d/empty"]


@pytest.fixture
def thin(tmp_path: Path, api: FakeStoreApi) -> tuple[Path, Snapshot]:
    """A repo with work on its pin, and the snapshot naming its thin bundle and base."""
    repo, pin = pinned_clone(tmp_path)
    base, bundle = tmp_path / "base.bundle", tmp_path / "thin.bundle"
    gitbundle.create_bundle(repo, base)
    commit_file(repo, "a.txt", "a\n")
    commit_on_app_ref(repo, "history", "edited\n")
    gitbundle.create_thin_bundle(repo, bundle, pin)
    header = Header(
        version=1,
        base_version=0,
        bundle_hash=api.add_file("thin", bundle.read_bytes()),
        base_bundle_hash=api.add_file("base", base.read_bytes()),
    )
    return repo, Snapshot(header, [])


def test_a_thin_bundle_is_restored_on_the_base_the_header_names(
    thin: tuple[Path, Snapshot], tmp_path: Path, store: HttpStore
) -> None:
    repo, snap = thin
    work = tmp_path / "work"
    (work / ".git").mkdir(parents=True)

    done = materialise(snap, work, tmp_path / "tier", store)

    assert git_state(work) == git_state(repo)
    assert done.fetched == 2


def test_a_workdir_that_has_the_pin_does_not_fetch_the_base(
    thin: tuple[Path, Snapshot], tmp_path: Path, store: HttpStore
) -> None:
    repo, snap = thin
    work, tier = tmp_path / "work", tmp_path / "tier"
    pin = git(repo, "rev-parse", "HEAD~1")
    git(tmp_path, "clone", "-q", "--depth=1", (tmp_path / "origin").as_uri(), str(work))
    assert git(work, "rev-parse", "HEAD") == pin

    done = materialise(snap, work, tier, store)

    assert git_state(work) == git_state(repo)
    assert done.fetched == 1
    assert not tier_object(tier, snap.header.base_bundle_hash).exists()


def test_a_thin_bundle_without_a_base_or_the_pin_is_refused(
    thin: tuple[Path, Snapshot], tmp_path: Path, store: HttpStore
) -> None:
    _repo, snap = thin
    work = tmp_path / "work"
    work.mkdir()
    orphan = replace(snap, header=replace(snap.header, base_bundle_hash=None))

    with pytest.raises(gitbundle.GitError, match="prerequisite"):
        materialise(orphan, work, tmp_path / "tier", store)


def test_a_row_with_special_bits_is_placed_without_them_and_stays_in_place(
    tmp_path: Path, store: HttpStore
) -> None:
    work, tier = tmp_path / "work", tmp_path / "tier"
    data = b"#!/bin/sh\n"
    blob = tier_object(tier, sha(data))
    blob.parent.mkdir(parents=True)
    blob.write_bytes(data)
    row = FileRow("run.sh", sha(data), len(data), 1_600_000_000 * SECOND, 0o7755)
    snap = Snapshot(Header(version=1, base_version=0), [row])

    materialise(snap, work, tier, store)

    assert stat.S_IMODE((work / "run.sh").stat().st_mode) == 0o755
    assert materialise(snap, work, tier, store).kept == 1
