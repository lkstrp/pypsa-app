"""The tiered store over a directory store and a moto bucket."""

from __future__ import annotations

import errno
import hashlib
import os
import threading
from dataclasses import replace
from typing import TYPE_CHECKING

import boto3
import pytest
from moto import mock_aws

from pypsa_app.backend.bucket.client import Bucket
from pypsa_app.backend.bucket.tiered import TieredStore
from pypsa_app.backend.errors import BlobCorruptError
from runner.contentstore import BUSY, DirectoryStore, Fill
from tests.support.bucket import put_chunked

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

NAME = "store"
DATA = b"hello bucket"
DIGEST = hashlib.sha256(DATA).hexdigest()


@pytest.fixture
def bucket() -> Iterator[Bucket]:
    with mock_aws():
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=NAME)
        yield Bucket(
            endpoint=None,
            name=NAME,
            access_key_id="k",
            secret_access_key="s",
            region="us-east-1",
            presign_seconds=600,
        )


@pytest.fixture
def local(tmp_path: Path) -> DirectoryStore:
    return DirectoryStore(tmp_path / "store")


@pytest.fixture
def tiered(local: DirectoryStore, bucket: Bucket) -> TieredStore:
    return TieredStore(local, bucket)


def publish(bucket: Bucket, data: bytes = DATA) -> str:
    digest = hashlib.sha256(data).hexdigest()
    bucket._client.put_object(Bucket=NAME, Key=f"objects/{digest}", Body=data)
    return digest


def test_has_is_local_or_bucket_and_holds_is_local(
    tiered: TieredStore, local: DirectoryStore, bucket: Bucket, tmp_path: Path
) -> None:
    assert not tiered.has(DIGEST)
    publish(bucket)
    assert tiered.has(DIGEST)
    assert not tiered.holds(DIGEST)
    src = tmp_path / "f"
    src.write_bytes(b"other")
    other = local.put(src)
    assert tiered.has(other)
    assert tiered.holds(other)


def test_size_prefers_local_then_bucket(tiered: TieredStore, bucket: Bucket) -> None:
    assert tiered.size(DIGEST) is None
    publish(bucket)
    assert tiered.size(DIGEST) == len(DATA)


def test_begin_pulls_a_bucket_blob_under_the_claim(
    tiered: TieredStore, local: DirectoryStore, bucket: Bucket
) -> None:
    publish(bucket)
    assert tiered.begin(DIGEST) is None
    assert local.has(DIGEST)
    assert local.open(DIGEST).read() == DATA
    assert not list(local.local_path(DIGEST).parent.glob("*.partial"))


def test_begin_on_a_miss_hands_back_the_fill_for_the_mirror(
    tiered: TieredStore, local: DirectoryStore
) -> None:
    got = tiered.begin(DIGEST)
    assert isinstance(got, Fill)
    got.close()
    assert not local.has(DIGEST)


def test_begin_nonblocking_is_busy_while_claimed(
    tiered: TieredStore, local: DirectoryStore, bucket: Bucket
) -> None:
    publish(bucket)
    held = local.begin(DIGEST)
    assert isinstance(held, Fill)
    assert tiered.begin(DIGEST, wait=False) is BUSY
    held.close()


def test_begin_refuses_a_blob_that_does_not_hash_to_its_key(
    tiered: TieredStore, local: DirectoryStore, bucket: Bucket
) -> None:
    bucket._client.put_object(Bucket=NAME, Key=f"objects/{DIGEST}", Body=b"tampered")
    with pytest.raises(BlobCorruptError) as caught:
        tiered.begin(DIGEST)
    assert caught.value.body()["digest"] == DIGEST
    assert caught.value.status_code == 502
    assert not local.has(DIGEST)
    assert not list(local.tmp_dir().glob("*"))


def test_open_refuses_a_blob_that_does_not_hash_to_its_key(
    tiered: TieredStore, local: DirectoryStore, bucket: Bucket
) -> None:
    bucket._client.put_object(Bucket=NAME, Key=f"objects/{DIGEST}", Body=b"tampered")
    with pytest.raises(BlobCorruptError):
        tiered.open(DIGEST)
    assert not local.has(DIGEST)
    assert not list(local.tmp_dir().glob("*"))


def test_local_path_and_open_materialize_a_bucket_blob(
    tiered: TieredStore, local: DirectoryStore, bucket: Bucket
) -> None:
    publish(bucket)
    path = tiered.local_path(DIGEST)
    assert path == local.local_path(DIGEST)
    assert path.read_bytes() == DATA


def test_open_materializes_a_bucket_blob(tiered: TieredStore, bucket: Bucket) -> None:
    publish(bucket)
    with tiered.open(DIGEST) as f:
        assert f.read() == DATA


def test_put_stays_local(
    tiered: TieredStore, local: DirectoryStore, bucket: Bucket, tmp_path: Path
) -> None:
    src = tmp_path / "f"
    src.write_bytes(b"fresh")
    digest = tiered.put(src)
    assert local.has(digest)
    assert bucket.head(digest) is None
    assert tiered.tmp_dir() == local.tmp_dir()


def test_a_chunked_blob_reassembles_through_the_store_to_its_hash(
    tiered: TieredStore, bucket: Bucket
) -> None:
    parts = [b"aaaa", b"bbbb", b"cc"]
    digest = put_chunked(bucket, parts)
    assert tiered.size(digest) == 10
    assert tiered.local_path(digest).read_bytes() == b"aaaabbbbcc"
    assert tiered.holds(digest)


def test_reassembly_rejects_a_part_with_corrupted_bytes(
    tiered: TieredStore, bucket: Bucket
) -> None:
    parts = [b"aaaa", b"bbbb", b"cc"]
    digest = put_chunked(bucket, parts)
    bucket.put_bytes(f"objects/{hashlib.sha256(parts[1]).hexdigest()}", b"bbXb")
    with pytest.raises(BlobCorruptError):
        tiered.begin(digest)
    assert not tiered.holds(digest)


def test_a_missing_part_falls_back_like_a_corrupted_one(
    tiered: TieredStore, bucket: Bucket
) -> None:
    parts = [b"aaaa", b"bbbb", b"cc"]
    digest = put_chunked(bucket, parts)
    chunk = hashlib.sha256(parts[1]).hexdigest()
    bucket._client.delete_object(Bucket=NAME, Key=f"objects/{chunk}")
    got = tiered.begin(digest)
    assert isinstance(got, Fill)
    got.close()
    assert not tiered.holds(digest)
    assert not list(tiered.tmp_dir().glob("*"))


def test_a_paused_cold_stream_does_not_hold_the_claim(
    tiered: TieredStore, bucket: Bucket
) -> None:
    data = os.urandom(4 * 1024 * 1024)
    digest = publish(bucket, data)
    stream = tiered.stream_fill(digest)
    result: list[object] = []
    try:
        assert next(stream)
        reader = threading.Thread(target=lambda: result.append(tiered.begin(digest)))
        reader.start()
        reader.join(timeout=10)
        stalled = reader.is_alive()
    finally:
        stream.close()
    reader.join(timeout=10)
    wait_for_fill_threads()
    assert not stalled
    assert result == [None]
    assert tiered.local.open(digest).read() == data
    assert not list(tiered.tmp_dir().glob("*"))


def test_closing_a_cold_stream_early_frees_the_claim_and_temp_file(
    tiered: TieredStore, bucket: Bucket
) -> None:
    digest = publish(bucket, os.urandom(1024 * 1024))
    stream = tiered.stream_fill(digest)
    next(stream)
    stream.close()
    wait_for_fill_threads()
    assert not list(tiered.tmp_dir().glob("*"))
    got = tiered.local.begin(digest, wait=False)
    assert got is None or isinstance(got, Fill)
    if got is not None:
        got.close()


def wait_for_fill_threads() -> None:
    for t in threading.enumerate():
        if t.name == "blob-fill":
            t.join(timeout=10)
    assert not any(t.name == "blob-fill" for t in threading.enumerate())


def test_closing_a_cold_stream_does_not_wait_on_a_blocked_bucket_read(
    tiered: TieredStore, bucket: Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    digest = publish(bucket)
    release = threading.Event()

    def pieces(_digest: str) -> Iterator[bytes]:
        yield b"aaaa"
        yield b"bbbb"
        release.wait(10)
        yield b"cccc"

    monkeypatch.setattr(tiered, "_bucket_pieces", pieces)
    stream = tiered.stream_fill(digest)
    assert next(stream) == b"aaaa"
    closer = threading.Thread(target=stream.close)
    closer.start()
    closer.join(timeout=2)
    returned = not closer.is_alive()
    release.set()
    closer.join(timeout=10)
    wait_for_fill_threads()
    assert returned
    assert not tiered.holds(digest)
    assert not list(tiered.tmp_dir().glob("*"))


def test_a_stop_after_the_last_piece_commits_nothing(
    tiered: TieredStore, bucket: Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    digest = publish(bucket)
    release = threading.Event()

    def pieces(_digest: str) -> Iterator[bytes]:
        yield DATA[:4]
        yield DATA[4:]
        release.wait(10)

    monkeypatch.setattr(tiered, "_bucket_pieces", pieces)
    stream = tiered.stream_fill(digest)
    assert next(stream) == DATA[:4]
    stream.close()
    release.set()
    wait_for_fill_threads()
    assert not tiered.holds(digest)
    assert not list(tiered.tmp_dir().glob("*"))


def test_a_failing_fill_thread_start_leaves_no_temp_file(
    tiered: TieredStore, bucket: Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    digest = publish(bucket)

    def refuse(_self: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(threading.Thread, "start", refuse)
    with pytest.raises(RuntimeError):
        next(tiered.stream_fill(digest))
    assert not list(tiered.tmp_dir().glob("*"))
    got = tiered.local.begin(digest, wait=False)
    assert isinstance(got, Fill)
    got.close()


class _FullDisk:
    """A writer that fails like a full disk: write, flush and close all raise."""

    def __init__(self, fd: int) -> None:
        os.close(fd)

    def write(self, _data: bytes) -> int:
        raise OSError(errno.EFBIG, "File too large")

    def flush(self) -> None:
        raise OSError(errno.EFBIG, "File too large")

    def close(self) -> None:
        raise OSError(errno.EFBIG, "File too large")


def test_a_failing_writer_close_still_releases_the_fill_claim(
    tiered: TieredStore, bucket: Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    digest = publish(bucket)
    monkeypatch.setattr(os, "fdopen", lambda fd, _mode: _FullDisk(fd))
    with pytest.raises(OSError, match="File too large"):
        list(tiered.stream_fill(digest))
    wait_for_fill_threads()
    assert not list(tiered.tmp_dir().glob("*"))
    got = tiered.local.begin(digest, wait=False)
    assert isinstance(got, Fill), got
    got.close()


@pytest.mark.parametrize("recorded", [8, 12])
def test_a_chunk_list_that_disagrees_with_its_part_sizes_reads_as_absent(
    tiered: TieredStore, bucket: Bucket, recorded: int
) -> None:
    parts = [b"aaaa", b"bbbb", b"cc"]
    digest = put_chunked(bucket, parts)
    chunks = bucket.chunk_list(digest)
    assert chunks is not None
    bucket.write_chunk_list(digest, replace(chunks, size=recorded))
    got = bytearray()

    def drain() -> None:
        for piece in tiered.stream_fill(digest):
            got.extend(piece)

    # `head_blob` reports a malformed chunk list as absent (#1257).
    with pytest.raises(FileNotFoundError):
        drain()
    assert not got
    wait_for_fill_threads()
    assert not tiered.holds(digest)
    assert not list(tiered.tmp_dir().glob("*"))


def _begin(tiered: TieredStore, digest: str) -> None:
    tiered.begin(digest)


def _stream(tiered: TieredStore, digest: str) -> None:
    b"".join(tiered.stream_fill(digest))


@pytest.mark.parametrize("read", [_begin, _stream])
def test_a_corrupt_bucket_object_is_deleted_and_leaves_nothing_in_the_tier(
    tiered: TieredStore, bucket: Bucket, read: Callable[[TieredStore, str], None]
) -> None:
    bucket._client.put_object(Bucket=NAME, Key=f"objects/{DIGEST}", Body=b"tampered")
    with pytest.raises(BlobCorruptError):
        read(tiered, DIGEST)
    wait_for_fill_threads()
    assert bucket.head(DIGEST) is None
    assert not tiered.holds(DIGEST)
    assert not list(tiered.tmp_dir().glob("*"))
