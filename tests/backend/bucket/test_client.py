"""Bucket client against moto, and against Garage where the real backends run."""

import hashlib
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import boto3
import pytest
from moto import mock_aws

from pypsa_app.backend.bucket import client, require_bucket
from pypsa_app.backend.bucket.client import (
    Bucket,
    BucketUnavailableError,
    ChunkList,
    Part,
)
from pypsa_app.backend.errors import BlobCorruptError
from pypsa_app.backend.settings import Settings
from tests.support import s3
from tests.support.bucket import put_chunked
from tests.support.settings import BUCKET_SETTINGS

DIGEST = "a" * 64
NAME = "store"


@pytest.fixture
def bucket():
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


def test_require_bucket_returns_the_installed_client(bucket: Bucket) -> None:
    client.install(bucket)
    assert require_bucket() is bucket


def test_from_settings_none_without_bucket() -> None:
    assert Bucket.from_settings(Settings(mode="local")) is None


def test_from_settings_builds_bucket() -> None:
    s = Settings(
        mode="server",
        database_url="postgresql+psycopg2://u:p@h/db",
        redis_url="redis://h/0",
        store_bucket_endpoint="http://garage:3900",
        store_bucket_name=NAME,
        store_bucket_access_key_id="k",
        store_bucket_secret_access_key="s",
        base_url=BUCKET_SETTINGS["base_url"],
        file_host_url=BUCKET_SETTINGS["file_host_url"],
        file_host_keys=BUCKET_SETTINGS["file_host_keys"],
    )
    assert isinstance(Bucket.from_settings(s), Bucket)


def test_from_settings_raises_on_a_none_setting() -> None:
    class Enabled(Settings):
        @property
        def store_bucket_enabled(self) -> bool:
            return True

    s = Enabled(
        mode="server",
        database_url="postgresql+psycopg2://u:p@h/db",
        redis_url="redis://h/0",
        store_bucket_endpoint="http://garage:3900",
        store_bucket_name=NAME,
        store_bucket_access_key_id="k",
        store_bucket_secret_access_key="s",
        base_url=BUCKET_SETTINGS["base_url"],
        file_host_url=BUCKET_SETTINGS["file_host_url"],
        file_host_keys=BUCKET_SETTINGS["file_host_keys"],
    )
    broken = s.model_copy(update={"store_bucket_name": None})
    with pytest.raises(RuntimeError, match="store_bucket_enabled"):
        Bucket.from_settings(broken)


def test_head_absent_is_none(bucket: Bucket) -> None:
    assert bucket.head(DIGEST) is None


def test_put_then_head_gives_size(bucket: Bucket) -> None:
    bucket._client.put_object(Bucket=NAME, Key=f"objects/{DIGEST}", Body=b"hello")
    assert bucket.head(DIGEST) == 5


def test_download(bucket: Bucket, tmp_path: Path) -> None:
    bucket._client.put_object(
        Bucket=NAME, Key=f"objects/{sha(b'hello')}", Body=b"hello"
    )
    dest = tmp_path / "out"
    bucket.download(sha(b"hello"), dest)
    assert dest.read_bytes() == b"hello"


def test_presigned_urls_carry_the_object_key(bucket: Bucket) -> None:
    for url in (bucket.presign_get(DIGEST), bucket.presign_put(DIGEST)):
        assert f"/{NAME}/objects/{DIGEST}" in url


def test_presigned_put_signs_the_checksum_of_the_digest(bucket: Bucket) -> None:
    query = parse_qs(urlsplit(bucket.presign_put(DIGEST)).query)
    assert query["X-Amz-SignedHeaders"] == ["host;x-amz-checksum-sha256"]


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_put_bytes_get_bytes_round_trip_outside_objects(bucket: Bucket) -> None:
    assert bucket.get_bytes("index/pointers/x/y.json") is None
    bucket.put_bytes("index/pointers/x/y.json", b"{}")
    bucket.put_bytes("index/pointers/x/z.json", b"[]")
    assert bucket.get_bytes("index/pointers/x/y.json") == b"{}"
    assert bucket.list_keys("index/pointers/x/") == [
        "index/pointers/x/y.json",
        "index/pointers/x/z.json",
    ]
    assert bucket.list_keys("nothing/") == []


def test_delete_keys_passes_over_a_missing_key() -> None:
    with s3.store_bucket() as b:
        b.put_bytes("index/here.json", b"{}")
        b.delete_keys(["index/here.json", "index/never-written.json"])
        assert b.get_bytes("index/here.json") is None


def test_delete_keys_raises_on_a_refused_key(
    bucket: Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    refused = {"Errors": [{"Key": "k", "Code": "AccessDenied", "Message": "no"}]}
    monkeypatch.setattr(bucket._client, "delete_objects", lambda **_: refused)
    with pytest.raises(BucketUnavailableError):
        bucket.delete_keys(["k"])


def test_list_keys_pages_past_a_thousand(bucket: Bucket) -> None:
    for i in range(1001):
        bucket.put_bytes(f"many/{i:04d}", b"")
    assert len(bucket.list_keys("many/")) == 1001


def test_head_blob_sizes_a_chunked_blob_from_its_list(bucket: Bucket) -> None:
    assert bucket.head_blob(DIGEST) is None
    digest = put_chunked(bucket, [b"aaaa", b"bbbb", b"cc"])
    assert bucket.head(digest) is None
    assert bucket.head_blob(digest) == 10
    bucket.put_bytes(f"objects/{DIGEST}", b"xyz")
    assert bucket.head_blob(DIGEST) == 3


def test_chunk_list_round_trips(bucket: Bucket) -> None:
    assert bucket.chunk_list(DIGEST) is None
    digest = put_chunked(bucket, [b"aaaa", b"bb"])
    assert bucket.chunk_list(digest) == ChunkList(
        size=6,
        part_size=4,
        parts=(Part(sha(b"aaaa"), 4), Part(sha(b"bb"), 2)),
    )


def test_iter_blob_streams_a_single_object_and_each_part(bucket: Bucket) -> None:
    bucket.put_bytes(f"objects/{sha(b'single')}", b"single")
    assert b"".join(bucket.iter_blob(sha(b"single"))) == b"single"
    digest = put_chunked(bucket, [b"aaaa", b"bbbb", b"cc"])
    assert b"".join(bucket.iter_blob(digest)) == b"aaaabbbbcc"


def test_download_reassembles_a_chunked_blob(bucket: Bucket, tmp_path: Path) -> None:
    digest = put_chunked(bucket, [b"aaaa", b"bbbb", b"cc"])
    dest = tmp_path / "out"
    bucket.download(digest, dest)
    assert dest.read_bytes() == b"aaaabbbbcc"


def _keys(bucket: Bucket) -> set[str]:
    return set(bucket.list_keys(""))


def test_a_wrong_single_body_raises_and_is_deleted(
    bucket: Bucket, tmp_path: Path
) -> None:
    digest = sha(b"right")
    bucket.put_bytes(f"objects/{digest}", b"wrong")
    with pytest.raises(BlobCorruptError) as caught:
        list(bucket.iter_blob(digest))
    assert caught.value.key == f"objects/{digest}"
    assert caught.value.extras() == {"digest": digest, "key": f"objects/{digest}"}
    assert bucket.head(digest) is None

    bucket.put_bytes(f"objects/{digest}", b"wrong")
    with pytest.raises(BlobCorruptError):
        bucket.download(digest, tmp_path / "out")
    assert bucket.head(digest) is None


def test_a_wrong_part_raises_and_only_it_is_deleted(bucket: Bucket) -> None:
    digest = put_chunked(bucket, [b"aaaa", b"bbbb", b"cc"])
    bad = sha(b"bbbb")
    bucket.put_bytes(f"objects/{bad}", b"bbbX")
    with pytest.raises(BlobCorruptError) as caught:
        list(bucket.iter_blob(digest))
    assert caught.value.key == f"objects/{bad}"
    assert _keys(bucket) == {
        f"objects/{sha(b'aaaa')}",
        f"objects/{sha(b'cc')}",
        f"chunks/{digest}",
    }


def test_a_part_of_the_wrong_size_raises(bucket: Bucket) -> None:
    part = Part(sha(b"aaaa"), 3)
    bucket.put_bytes(f"objects/{part.hash}", b"aaaa")
    with pytest.raises(BlobCorruptError) as caught:
        list(bucket.iter_part(part))
    assert caught.value.key is None
    assert bucket.head(part.hash) == 4


def test_a_hash_valid_part_survives_a_wrong_recorded_size(bucket: Bucket) -> None:
    good = put_chunked(bucket, [b"aaaa", b"bb"])
    other = sha(b"aaaa" + b"cc")
    bucket.put_bytes(f"objects/{sha(b'cc')}", b"cc")
    bucket.write_chunk_list(
        other, ChunkList(6, 4, (Part(sha(b"aaaa"), 3), Part(sha(b"cc"), 3)))
    )
    with pytest.raises(BlobCorruptError):
        list(bucket.iter_blob(other))
    assert bucket.head(sha(b"aaaa")) == 4
    assert b"".join(bucket.iter_blob(good)) == b"aaaabb"


def test_correct_parts_under_a_wrong_chunk_list_fail_the_whole_check(
    bucket: Bucket,
) -> None:
    digest = put_chunked(bucket, [b"aaaa", b"bbbb"])
    swapped = ChunkList(8, 4, (Part(sha(b"bbbb"), 4), Part(sha(b"aaaa"), 4)))
    bucket.write_chunk_list(digest, swapped)
    with pytest.raises(BlobCorruptError) as caught:
        list(bucket.iter_blob(digest))
    assert caught.value.key == f"chunks/{digest}"
    assert bucket.chunk_list(digest) is None
    assert bucket.head(sha(b"aaaa")) == 4


def test_a_chunked_stream_never_exceeds_its_declared_size(
    bucket: Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys.modules[Bucket.__module__], "_READ_CHUNK", 4)
    digest = put_chunked(bucket, [b"aaaa", b"bbbb"])
    bucket.put_bytes(f"objects/{sha(b'aaaa')}", b"X" * 16)
    got: list[bytes] = []
    with pytest.raises(BlobCorruptError):
        _drain(bucket.iter_blob(digest), got)
    assert sum(len(p) for p in got) <= 8
    assert bucket.head(sha(b"aaaa")) is None


def _drain(pieces: Iterator[bytes], got: list[bytes]) -> None:
    for piece in pieces:
        got.append(piece)  # noqa: PERF402


def test_the_last_piece_of_a_wrong_single_body_is_never_yielded(
    bucket: Bucket,
) -> None:
    digest = sha(b"right")
    bucket.put_bytes(f"objects/{digest}", b"wrong")
    got: list[bytes] = []
    with pytest.raises(BlobCorruptError):
        _drain(bucket.iter_blob(digest), got)
    assert b"wrong" not in got


def test_the_last_piece_of_a_wrong_last_part_is_never_yielded(bucket: Bucket) -> None:
    digest = put_chunked(bucket, [b"aaaa", b"bbbb"])
    bucket.put_bytes(f"objects/{sha(b'bbbb')}", b"bbbX")
    got: list[bytes] = []
    with pytest.raises(BlobCorruptError):
        _drain(bucket.iter_blob(digest), got)
    assert b"bbbX" not in got


@pytest.mark.parametrize(
    "raw",
    [
        b"not json",
        b"[]",
        b'{"size": 1, "part_size": 1}',
        b'{"size": "1", "part_size": 1, "parts": [{"hash": "a", "size": 1}]}',
        b'{"size": 1, "part_size": 1, "parts": []}',
        b'{"size": 5, "part_size": 4, "parts": [{"hash": "a", "size": 4}]}',
    ],
)
def test_a_malformed_chunk_list_raises_without_a_delete(
    bucket: Bucket, raw: bytes
) -> None:
    bucket.put_bytes(f"chunks/{DIGEST}", raw)
    with pytest.raises(BlobCorruptError):
        bucket.chunk_list(DIGEST)
    with pytest.raises(BlobCorruptError):
        list(bucket.iter_blob(DIGEST))
    assert bucket.head_blob(DIGEST) is None
    assert _keys(bucket) == {f"chunks/{DIGEST}"}


def test_chunk_parts_still_names_the_parts_of_a_list_with_a_bad_total(
    bucket: Bucket,
) -> None:
    digest = put_chunked(bucket, [b"aaaa", b"bbbb"])
    bucket.write_chunk_list(
        digest, ChunkList(9, 4, (Part(sha(b"aaaa"), 4), Part(sha(b"bbbb"), 4)))
    )
    assert {p.hash for p in bucket.chunk_parts(digest)} == {sha(b"aaaa"), sha(b"bbbb")}


def test_chunk_parts_keeps_the_readable_entries_of_a_damaged_list(
    bucket: Bucket,
) -> None:
    doc = {"parts": [{"hash": "a", "size": "4"}, {"size": 4}, "b", {"hash": "c"}]}
    bucket.put_bytes(f"chunks/{DIGEST}", json.dumps(doc).encode())
    assert [p.hash for p in bucket.chunk_parts(DIGEST)] == ["a", "c"]
    bucket.put_bytes(f"chunks/{DIGEST}", b"not json")
    assert bucket.chunk_parts(DIGEST) == ()


def test_head_blob_is_none_once_a_part_is_deleted(bucket: Bucket) -> None:
    digest = put_chunked(bucket, [b"aaaa", b"bbbb", b"aaaa"])
    assert bucket.head_blob(digest) == 12
    bucket.delete_keys([f"objects/{sha(b'bbbb')}"])
    assert bucket.head_blob(digest) is None


def test_a_good_blob_round_trips(bucket: Bucket, tmp_path: Path) -> None:
    bucket.put_bytes(f"objects/{sha(b'single')}", b"single")
    assert b"".join(bucket.iter_blob(sha(b"single"))) == b"single"
    bucket.download(sha(b"single"), tmp_path / "s")
    assert (tmp_path / "s").read_bytes() == b"single"
    digest = put_chunked(bucket, [b"aaaa", b"bbbb", b"cc"])
    assert b"".join(bucket.iter_blob(digest)) == b"aaaabbbbcc"
    part = Part(sha(b"aaaa"), 4)
    assert b"".join(bucket.iter_part(part)) == b"aaaa"


def test_head_blob_is_none_once_a_part_shrinks(bucket: Bucket) -> None:
    digest = put_chunked(bucket, [b"aaaa", b"bbbb"])
    bucket.put_bytes(f"objects/{sha(b'bbbb')}", b"bb")
    assert bucket.head_blob(digest) is None
