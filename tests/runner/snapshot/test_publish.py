"""Publishing a workdir through the store routes."""

from __future__ import annotations

import hashlib
import os
import subprocess
from typing import TYPE_CHECKING

import pytest

from runner.plugin.pypsa_app_snapshot.client import StoreError
from runner.plugin.pypsa_app_snapshot.publish import Producer, publish
from tests.support.snapshot_tree import link_tree

if TYPE_CHECKING:
    from pathlib import Path

    from runner.plugin.pypsa_app_snapshot.client import HttpStore
    from tests.support.fakes.storeapi import FakeStoreApi

PRODUCER = Producer(cause="write")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def put(workdir: Path, rel: str, data: bytes) -> None:
    path = workdir / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.utime(path, ns=(1_600_000_000 * 10**9,) * 2)


def test_publish_uploads_only_missing_blobs_then_the_next_version(
    workdir: Path, tier: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    put(workdir, "a.txt", b"alpha")
    put(workdir, "dir/b.txt", b"beta")
    api.blobs[sha(b"alpha")] = b"alpha"

    first = publish(workdir, tier, store, base=None, producer=PRODUCER)
    assert (first.version, first.written, first.uploaded) == (1, True, 1)
    assert api.blobs[sha(b"beta")] == b"beta"

    put(workdir, "dir/c.txt", b"gamma")
    base = store.snapshot(None)
    assert base is not None
    second = publish(workdir, tier, store, base=base, producer=PRODUCER)
    assert (second.version, second.written, second.uploaded) == (2, True, 1)

    current = store.snapshot(None)
    assert current is not None
    assert current.header.version == 2
    assert {f.path: f.hash for f in current.files} == {
        "a.txt": sha(b"alpha"),
        "dir/b.txt": sha(b"beta"),
        "dir/c.txt": sha(b"gamma"),
    }
    assert len(api.snapshots[store.project_id]) == 2


def test_an_unchanged_tree_publishes_nothing(
    workdir: Path, tier: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    put(workdir, "a.txt", b"alpha")
    publish(workdir, tier, store, base=None, producer=PRODUCER)
    base = store.snapshot(None)
    api.requests.clear()

    again = publish(workdir, tier, store, base=base, producer=PRODUCER)
    assert (again.version, again.written, again.uploaded) == (1, False, 0)
    assert api.requests == []


def test_a_chunked_blob_is_uploaded_in_parts(
    workdir: Path, tier: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    data = b"0123456789abcdefghij"  # 20 bytes over 8-byte parts
    put(workdir, "big.bin", data)

    publish(workdir, tier, store, base=None, producer=PRODUCER)
    assert sha(data) in api.chunks
    assert api.blob_bytes(sha(data)) == data


def test_a_corrupt_completion_is_retried_once_with_the_missing_part_only(
    workdir: Path, tier: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    data = b"0123456789abcdefghij"  # 20 bytes over 8-byte parts: 3 parts
    put(workdir, "big.bin", data)
    api.corrupt_completions = 1

    publish(workdir, tier, store, base=None, producer=PRODUCER)

    assert len(api.calls("POST", "/api/v1/store/uploads/complete")) == 2
    assert len(api.calls("PUT", "/s3/")) == 4
    assert api.blob_bytes(sha(data)) == data


def test_two_corrupt_completions_raise_a_store_error(
    workdir: Path, tier: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    put(workdir, "big.bin", b"0123456789abcdefghij")
    api.corrupt_completions = 2

    with pytest.raises(StoreError):
        publish(workdir, tier, store, base=None, producer=PRODUCER)

    assert len(api.calls("POST", "/api/v1/store/uploads/complete")) == 2


def test_publish_proposes_from_base_without_a_version(
    workdir: Path, tier: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    put(workdir, "a.txt", b"alpha")
    publish(workdir, tier, store, base=None, producer=PRODUCER)
    put(workdir, "a.txt", b"another")
    base = store.snapshot(None)

    publish(workdir, tier, store, base=base, producer=PRODUCER)

    sent = api.snapshot_posts
    assert ["version" in b for b in sent] == [False, False]
    assert [b["base_version"] for b in sent] == [0, 1]


def test_publish_reports_a_merge(workdir: Path, tier: Path, store: HttpStore) -> None:
    put(workdir, "a.txt", b"alpha")
    publish(workdir, tier, store, base=None, producer=PRODUCER)
    put(workdir, "b.txt", b"beta")
    publish(workdir, tier, store, base=store.snapshot(1), producer=PRODUCER)
    put(workdir, "c.txt", b"gamma")

    stale = publish(workdir, tier, store, base=store.snapshot(1), producer=PRODUCER)

    assert (stale.version, stale.merged) == (3, True)


def test_publish_excludes_the_given_patterns(
    workdir: Path, tier: Path, store: HttpStore
) -> None:
    put(workdir, "a.txt", b"alpha")
    put(workdir, "scratch/x.bin", b"x")

    publish(workdir, tier, store, base=None, producer=PRODUCER, exclude=("scratch",))

    snap = store.snapshot(None)
    assert [f.path for f in snap.files] == ["a.txt"]


def git(workdir: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=workdir,
        check=True,
        capture_output=True,
    )


def test_git_history_is_bundled_and_the_bundle_reused(
    workdir: Path, tier: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    git(workdir, "init", "-q", "-b", "main")
    put(workdir, "a.txt", b"alpha")
    git(workdir, "add", "a.txt")
    git(workdir, "commit", "-qm", "init")
    git(workdir, "update-ref", "refs/pypsa-app/anchor", "HEAD")

    publish(workdir, tier, store, base=None, producer=PRODUCER)
    base = store.snapshot(None)
    assert base is not None
    assert base.header.bundle_hash is not None
    assert api.blob_size(base.header.bundle_hash)
    assert base.header.refs_digest is not None
    assert not any(f.path.startswith(".git/") for f in base.files)

    kept = workdir / ".pypsa-app/state/bundle.git"
    before = kept.stat().st_ino
    put(workdir, "b.txt", b"beta")
    publish(workdir, tier, store, base=base, producer=PRODUCER)
    assert kept.stat().st_ino == before
    again = store.snapshot(None)
    assert again is not None
    assert (again.header.version, again.header.bundle_hash) == (
        2,
        base.header.bundle_hash,
    )


def test_the_body_carries_folders_and_in_project_links(
    workdir: Path, tier: Path, store: HttpStore, api: FakeStoreApi, tmp_path: Path
) -> None:
    link_tree(workdir, tmp_path, file_mtime_ns=1_600_000_000 * 10**9)

    result = publish(workdir, tier, store, base=None, producer=PRODUCER)

    assert result.written
    posted = {e["path"]: e for e in api.snapshot_posts[-1]["entries"]}
    assert set(posted) == {"results/plots", "latest", "abs"}
    assert posted["results/plots"]["kind"] == "dir"
    assert posted["latest"]["target"] == "results/2026-12-01"
    assert posted["abs"]["target"] == "results/2026-12-01/a.csv"
    assert [f["path"] for f in api.snapshot_posts[-1]["files"]] == [
        "results/2026-12-01/a.csv"
    ]


def test_skipped_paths_are_listed_with_their_reason_and_the_publish_succeeds(
    workdir: Path, tier: Path, store: HttpStore, api: FakeStoreApi, tmp_path: Path
) -> None:
    link_tree(workdir, tmp_path, file_mtime_ns=1_600_000_000 * 10**9)

    result = publish(workdir, tier, store, base=None, producer=PRODUCER)

    assert result.version == 1
    assert {(s.path, s.reason) for s in result.skipped} == {
        ("out", "outside_root"),
        ("dangling", "dangling"),
        ("pipe", "special"),
    }


def test_a_folder_holding_only_a_fifo_stays_a_dir_entry(
    workdir: Path, tier: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    (workdir / "fifos").mkdir()
    os.mkfifo(workdir / "fifos/pipe")

    result = publish(workdir, tier, store, base=None, producer=PRODUCER)

    assert [e["path"] for e in api.snapshot_posts[-1]["entries"]] == ["fifos"]
    assert [(s.path, s.reason) for s in result.skipped] == [("fifos/pipe", "special")]


def test_a_new_empty_folder_is_the_only_change_that_publishes(
    workdir: Path, tier: Path, store: HttpStore
) -> None:
    put(workdir, "a.txt", b"alpha")
    publish(workdir, tier, store, base=None, producer=PRODUCER)
    base = store.snapshot(None)
    assert base is not None
    assert not publish(workdir, tier, store, base=base, producer=PRODUCER).written

    (workdir / "empty").mkdir()
    result = publish(workdir, tier, store, base=base, producer=PRODUCER)

    assert (result.version, result.written) == (2, True)
    again = store.snapshot(None)
    assert again is not None
    assert [e.path for e in again.entries] == ["empty"]


def test_the_stores_conflicts_reach_the_result(
    workdir: Path, tier: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    put(workdir, "a.txt", b"alpha")
    api.conflicts = ["a.txt"]

    result = publish(workdir, tier, store, base=None, producer=PRODUCER)

    assert result.conflicts == ("a.txt",)
