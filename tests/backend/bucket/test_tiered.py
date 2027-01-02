"""The tiered store over a directory store and a moto bucket."""

from __future__ import annotations

import hashlib
import os
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend.bucket.tiered import TieredStore
from pypsa_app.backend.errors import BlobCorruptError, UnavailableError
from runner.contentstore import DirectoryStore, Fill
from tests.support.bucket import put_chunked
from tests.support.disk import patch_free_space

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from pypsa_app.backend.bucket.client import Bucket

NAME = "store"
DATA = b"hello bucket"
DIGEST = hashlib.sha256(DATA).hexdigest()
YEAR_2000_NS = 946_684_800 * 10**9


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


def _read_through_local_path(tiered: TieredStore, local: DirectoryStore) -> bytes:
    path = tiered.local_path(DIGEST)
    assert path == local.local_path(DIGEST)
    return path.read_bytes()


def _read_through_open(tiered: TieredStore, _local: DirectoryStore) -> bytes:
    with tiered.open(DIGEST) as f:
        return f.read()


@pytest.mark.parametrize(
    "read",
    [_read_through_local_path, _read_through_open],
    ids=["local_path", "open"],
)
def test_a_bucket_blob_is_materialized_on_access(
    tiered: TieredStore, local: DirectoryStore, bucket: Bucket, read
) -> None:
    publish(bucket)
    assert read(tiered, local) == DATA
    assert local.has(DIGEST)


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


class BucketReads:
    """Counts the pieces read from the bucket and the responses still open."""

    def __init__(self, bucket: Bucket, monkeypatch: pytest.MonkeyPatch) -> None:
        self.pieces = 0
        self.open_responses = 0
        # Held so that only an explicit close, never garbage collection, ends a read.
        self._held: list[Iterator[bytes]] = []
        get_object = bucket._client.get_object

        def watched_get(**kwargs: str) -> dict[str, Any]:
            self.open_responses += 1
            response = get_object(**kwargs)
            return {**response, "Body": _WatchedBody(response["Body"], self)}

        monkeypatch.setattr(bucket._client, "get_object", watched_get)
        for name in ("iter_blob", "iter_part"):
            monkeypatch.setattr(bucket, name, self._holding(getattr(bucket, name)))

    def _holding(
        self, read: Callable[[Any], Iterator[bytes]]
    ) -> Callable[[Any], Iterator[bytes]]:
        def held(key: Any) -> Iterator[bytes]:
            self._held.append(read(key))
            return self._held[-1]

        return held


class _WatchedBody:
    def __init__(self, real: Any, reads: BucketReads) -> None:
        self._real = real
        self._reads = reads

    def read(self) -> bytes:
        return self._real.read()

    def iter_chunks(self, size: int) -> Iterator[bytes]:
        for piece in self._real.iter_chunks(size):
            self._reads.pieces += 1
            yield piece

    def close(self) -> None:
        self._real.close()
        self._reads.open_responses -= 1


def assert_nothing_on_disk(tiered: TieredStore, digest: str) -> None:
    assert not tiered.holds(digest)
    assert not [p for p in tiered.local.root.rglob("*") if p.is_file()]


def test_a_large_blob_starts_before_it_is_read_and_leaves_nothing_on_disk(
    tiered: TieredStore, bucket: Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = os.urandom(5 * 1024 * 1024)
    digest = publish(bucket, data)
    reads = BucketReads(bucket, monkeypatch)
    stream = tiered.stream(digest, len(data))

    first = next(stream)

    assert reads.pieces <= 2
    assert first + b"".join(stream) == data
    assert_nothing_on_disk(tiered, digest)


@pytest.mark.parametrize("chunked", [False, True], ids=["single", "chunked"])
def test_closing_a_stream_early_ends_the_read_from_the_bucket(
    tiered: TieredStore,
    bucket: Bucket,
    monkeypatch: pytest.MonkeyPatch,
    chunked: bool,  # noqa: FBT001
) -> None:
    parts = [os.urandom(1024 * 1024 * 2) for _ in range(3)]
    data = b"".join(parts)
    digest = put_chunked(bucket, parts) if chunked else publish(bucket, data)
    reads = BucketReads(bucket, monkeypatch)
    stream = tiered.stream(digest, len(data))
    next(stream)
    read = reads.pieces
    opened = reads.open_responses

    stream.close()

    assert opened > 0
    assert reads.open_responses == 0
    assert reads.pieces == read


def test_a_stream_with_wrong_bytes_is_cut_before_its_end(
    tiered: TieredStore, bucket: Bucket
) -> None:
    bad = b"x" * (3 * 1024 * 1024)
    bucket.put_bytes(f"objects/{DIGEST}", bad)
    got = bytearray()

    with pytest.raises(BlobCorruptError):
        drain_into(got, tiered.stream(DIGEST, len(bad)))

    assert len(got) < len(bad)
    assert_nothing_on_disk(tiered, DIGEST)


def test_a_stream_of_a_blob_gone_from_the_bucket_is_not_found(
    tiered: TieredStore,
) -> None:
    with pytest.raises(FileNotFoundError):
        next(tiered.stream(DIGEST, len(DATA)))


def drain_into(got: bytearray, stream: Iterator[bytes]) -> None:
    for piece in stream:
        got.extend(piece)


@pytest.mark.parametrize("recorded", [8, 12])
def test_a_chunked_stream_that_disagrees_with_its_recorded_size_is_corrupt(
    tiered: TieredStore, bucket: Bucket, recorded: int
) -> None:
    parts = [b"aaaa", b"bbbb", b"cc"]
    digest = put_chunked(bucket, parts)
    chunks = bucket.chunk_list(digest)
    assert chunks is not None
    bucket.write_chunk_list(digest, replace(chunks, size=recorded))
    got = bytearray()

    with pytest.raises(BlobCorruptError):
        drain_into(got, tiered.stream(digest, recorded))

    assert len(got) < min(recorded, 10)
    assert_nothing_on_disk(tiered, digest)


def _pull_by_begin(tiered: TieredStore, digest: str) -> None:
    tiered.begin(digest)


def _pull_by_open(tiered: TieredStore, digest: str) -> None:
    tiered.open(digest).close()


PULLS = pytest.mark.parametrize(
    "pull",
    [_pull_by_begin, _pull_by_open],
    ids=["begin", "open"],
)
BLOBS = pytest.mark.parametrize("chunked", [False, True], ids=["single", "chunked"])


def publish_as(bucket: Bucket, *, chunked: bool) -> str:
    return put_chunked(bucket, [DATA[:5], DATA[5:]]) if chunked else publish(bucket)


@PULLS
@BLOBS
def test_a_blob_over_the_free_space_is_refused_before_any_download(
    tiered: TieredStore,
    bucket: Bucket,
    monkeypatch: pytest.MonkeyPatch,
    pull,
    chunked: bool,  # noqa: FBT001
) -> None:
    digest = publish_as(bucket, chunked=chunked)
    patch_free_space(monkeypatch, len(DATA) - 1)
    downloads: list[str] = []
    for name in ("download", "iter_blob", "iter_part"):
        monkeypatch.setattr(bucket, name, lambda *_a, name=name: downloads.append(name))

    with pytest.raises(UnavailableError) as caught:
        pull(tiered, digest)

    assert caught.value.detail == "the hub has no free space for this file"
    assert not downloads
    assert not list(tiered.tmp_dir().iterdir())
    got = tiered.local.begin(digest)
    assert isinstance(got, Fill)
    got.close()


@PULLS
@BLOBS
def test_a_blob_of_exactly_the_free_space_is_pulled(
    tiered: TieredStore,
    bucket: Bucket,
    monkeypatch: pytest.MonkeyPatch,
    pull,
    chunked: bool,  # noqa: FBT001
) -> None:
    digest = publish_as(bucket, chunked=chunked)
    patch_free_space(monkeypatch, len(DATA))

    pull(tiered, digest)

    assert tiered.holds(digest)


@PULLS
@BLOBS
def test_a_pulled_blob_is_dated_2000(
    tiered: TieredStore,
    bucket: Bucket,
    pull,
    chunked: bool,  # noqa: FBT001
) -> None:
    digest = publish_as(bucket, chunked=chunked)

    pull(tiered, digest)

    assert tiered.local_path(digest).stat().st_mtime_ns == YEAR_2000_NS


def test_a_file_put_into_the_store_keeps_its_own_date(
    tiered: TieredStore, tmp_path: Path
) -> None:
    src = tmp_path / "upload"
    src.write_bytes(DATA)
    os.utime(src, ns=(1_600_000_000 * 10**9,) * 2)

    digest = tiered.put(src, move=True)

    assert tiered.local_path(digest).stat().st_mtime_ns == 1_600_000_000 * 10**9


@PULLS
def test_a_blob_with_wrong_bytes_is_refused_and_leaves_nothing(
    tiered: TieredStore, bucket: Bucket, pull
) -> None:
    bucket.put_bytes(f"objects/{DIGEST}", b"tampered")

    with pytest.raises(BlobCorruptError):
        pull(tiered, DIGEST)

    assert not tiered.holds(DIGEST)
    assert not list(tiered.tmp_dir().iterdir())
