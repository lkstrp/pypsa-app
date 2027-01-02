"""Bucket client against moto, and against Garage where the real backends run."""

import base64
import hashlib
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from boto3.exceptions import RetriesExceededError
from botocore.exceptions import (
    ClientError,
    EndpointConnectionError,
    ResponseStreamingError,
)

from pypsa_app.backend.bucket import client, holder, require_bucket
from pypsa_app.backend.bucket.client import Bucket
from pypsa_app.backend.bucket.types import BucketUnavailableError, ChunkList, Part
from pypsa_app.backend.settings import Settings
from tests.support import s3
from tests.support.bucket import put_chunked
from tests.support.procs import run_without
from tests.support.settings import BUCKET_SETTINGS

DIGEST = "a" * 64
NAME = "store"


def test_require_bucket_returns_the_installed_client(bucket: Bucket) -> None:
    holder.install(bucket)
    assert require_bucket() is bucket


def test_from_settings_none_without_bucket() -> None:
    assert Bucket.from_settings(Settings(mode="local")) is None


SERVER_KWARGS: dict[str, Any] = {
    "mode": "server",
    "infra": {
        "database_url": "postgresql+psycopg2://u:p@h/db",
        "redis_url": "redis://h/0",
    },
    "store": {
        "bucket_endpoint": "http://garage:3900",
        "bucket_name": NAME,
        "bucket_access_key_id": "k",
        "bucket_secret_access_key": "s",
        "file_host_url": BUCKET_SETTINGS["store"]["file_host_url"],
        "file_host_keys": BUCKET_SETTINGS["store"]["file_host_keys"],
    },
    "app": {"base_url": BUCKET_SETTINGS["app"]["base_url"]},
}


def _server_settings(settings_cls: type[Settings] = Settings) -> Settings:
    return settings_cls(**SERVER_KWARGS)


def test_from_settings_builds_bucket() -> None:
    built = Bucket.from_settings(_server_settings())
    assert built is not None
    url = urlsplit(built.presign_get(DIGEST))
    assert f"{url.scheme}://{url.netloc}{url.path}" == (
        f"http://garage:3900/{NAME}/objects/{DIGEST}"
    )
    assert parse_qs(url.query)["X-Amz-Credential"][0].startswith("k/")


def test_from_settings_raises_on_a_none_setting() -> None:
    class Enabled(Settings):
        @property
        def store_bucket_enabled(self) -> bool:
            return True

    s = _server_settings(Enabled)
    broken = s.model_copy(
        update={"store": s.store.model_copy(update={"bucket_name": None})}
    )
    with pytest.raises(RuntimeError, match="store_bucket_enabled"):
        Bucket.from_settings(broken)


def test_local_mode_never_loads_the_s3_client(tmp_path: Path) -> None:
    # Blocked rather than looked up afterwards, as rasterio imports an installed boto3.
    result = run_without(
        ("boto3", "botocore"),
        """
import pypsa_app.backend.main
from pypsa_app.backend.bucket import bucket

assert bucket() is None
assert "pypsa_app.backend.bucket.client" not in sys.modules
""",
        tmp_path,
        {"PYPSA_APP_MODE": "local"},
    )
    assert result.returncode == 0, result.stderr[-2000:]


def test_the_first_use_of_a_configured_bucket_keeps_the_holder(tmp_path: Path) -> None:
    result = run_without(
        (),
        f"""
from pypsa_app.backend import bucket as package, settings
from pypsa_app.backend.process_state import Holder

settings.install(settings.Settings(**{SERVER_KWARGS!r}))
built = package.bucket()

from pypsa_app.backend.bucket.client import Bucket

assert isinstance(built, Bucket)
assert isinstance(package.holder, Holder)
assert package.holder.current() is built
""",
        tmp_path,
        {"PYPSA_APP_MODE": "local"},
    )
    assert result.returncode == 0, result.stderr[-2000:]


def test_head_gives_none_when_absent_and_the_size_once_put(bucket: Bucket) -> None:
    assert bucket.head(DIGEST) is None
    bucket._client.put_object(Bucket=NAME, Key=f"objects/{DIGEST}", Body=b"hello")
    assert bucket.head(DIGEST) == 5


def test_download(bucket: Bucket, tmp_path: Path) -> None:
    bucket._client.put_object(Bucket=NAME, Key=f"objects/{DIGEST}", Body=b"hello")
    dest = tmp_path / "out"
    bucket.download(DIGEST, dest)
    assert dest.read_bytes() == b"hello"


def test_presigned_urls_carry_the_object_key_and_put_signs_the_checksum(
    bucket: Bucket,
) -> None:
    for url in (bucket.presign_get(DIGEST), bucket.presign_put(DIGEST)):
        assert f"/{NAME}/objects/{DIGEST}" in url
    query = parse_qs(urlsplit(bucket.presign_put(DIGEST)).query)
    assert query["X-Amz-SignedHeaders"] == ["host;x-amz-checksum-sha256"]


def test_presigned_get_downloads_and_put_sets_no_response_headers(
    bucket: Bucket,
) -> None:
    get = parse_qs(urlsplit(bucket.presign_get(DIGEST)).query)
    assert get["response-content-type"] == ["application/octet-stream"]
    assert get["response-content-disposition"] == ["attachment"]
    put = parse_qs(urlsplit(bucket.presign_put(DIGEST)).query)
    assert "response-content-type" not in put
    assert "response-content-disposition" not in put


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_put_bytes_get_bytes_round_trip_outside_objects(bucket: Bucket) -> None:
    assert bucket.get_bytes("index/pointers/x/y.json") is None
    bucket.put_bytes("index/pointers/x/y.json", b"{}")
    bucket.put_bytes("index/pointers/x/z.json", b"[]")
    assert bucket.get_bytes("index/pointers/x/y.json") == b"{}"
    assert [o.key for o in bucket.list_objects("index/pointers/x/")] == [
        "index/pointers/x/y.json",
        "index/pointers/x/z.json",
    ]
    assert bucket.list_objects("nothing/") == []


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


def test_list_objects_pages_past_a_thousand(bucket: Bucket) -> None:
    for i in range(1001):
        bucket.put_bytes(f"many/{i:04d}", b"")
    listed = [o.key for o in bucket.list_objects("many/")]
    assert listed == [f"many/{i:04d}" for i in range(1001)]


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
    bucket.put_bytes(f"objects/{DIGEST}", b"single")
    assert b"".join(bucket.iter_blob(DIGEST)) == b"single"
    digest = put_chunked(bucket, [b"aaaa", b"bbbb", b"cc"])
    assert b"".join(bucket.iter_blob(digest)) == b"aaaabbbbcc"


def test_download_reassembles_a_chunked_blob(bucket: Bucket, tmp_path: Path) -> None:
    digest = put_chunked(bucket, [b"aaaa", b"bbbb", b"cc"])
    dest = tmp_path / "out"
    bucket.download(digest, dest)
    assert dest.read_bytes() == b"aaaabbbbcc"


def _checksum_of(bucket: Bucket, key: str) -> str:
    head = bucket._client.head_object(Bucket=NAME, Key=key, ChecksumMode="ENABLED")
    return head["ChecksumSHA256"]


def test_upload_file_stores_the_file_with_its_checksum(
    bucket: Bucket, tmp_path: Path
) -> None:
    path = tmp_path / "f"
    path.write_bytes(b"hello")
    digest = hashlib.sha256(b"hello").hexdigest()

    bucket.upload_file(f"objects/{digest}", path, digest)

    assert bucket.get_bytes(f"objects/{digest}") == b"hello"
    assert _checksum_of(bucket, f"objects/{digest}") == base64.b64encode(
        bytes.fromhex(digest)
    ).decode("ascii")


def test_upload_file_above_the_single_put_limit_is_multipart(
    bucket: Bucket, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(client, "_SINGLE_PUT_LIMIT", 6 * 1024 * 1024)
    data = bytes(9 * 1024 * 1024)
    path = tmp_path / "f"
    path.write_bytes(data)

    bucket.upload_file("objects/big", path, hashlib.sha256(data).hexdigest())

    assert bucket.get_bytes("objects/big") == data
    etag = bucket._client.head_object(Bucket=NAME, Key="objects/big")["ETag"]
    assert etag.strip('"').endswith("-2")


def test_upload_file_reports_a_refused_write(bucket: Bucket, tmp_path: Path) -> None:
    path = tmp_path / "f"
    path.write_bytes(b"hello")
    bucket.name = "nowhere"

    with pytest.raises(BucketUnavailableError, match="objects/x"):
        bucket.upload_file("objects/x", path, DIGEST)


def test_put_bytes_sets_the_cache_control(bucket: Bucket) -> None:
    bucket.put_bytes("index.json", b"{}", cache_control="max-age=60")

    head = bucket._client.head_object(Bucket=NAME, Key="index.json")
    assert head["CacheControl"] == "max-age=60"


def _refused(**_: object) -> None:
    error = {"Error": {"Code": "403", "Message": "Forbidden"}}
    raise ClientError(error, "Read")


def _unreachable(**_: object) -> None:
    raise EndpointConnectionError(endpoint_url="http://garage:3900")


FAILURES = pytest.mark.parametrize(
    "failure", [_unreachable, _refused], ids=["unreachable", "refused"]
)

# Each read with the S3 call it makes, over a blob that is there.
READS = {
    "head": ("head_object", lambda b, _: b.head(DIGEST)),
    "get_bytes": ("get_object", lambda b, _: b.get_bytes(f"objects/{DIGEST}")),
    "list_objects": ("list_objects_v2", lambda b, _: b.list_objects("objects/")),
    "iter_part": ("get_object", lambda b, _: list(b.iter_part(Part(DIGEST, 5)))),
    "download": ("download_file", lambda b, d: b.download(DIGEST, d)),
    "presign_get": ("generate_presigned_url", lambda b, _: b.presign_get(DIGEST)),
    "presign_put": ("generate_presigned_url", lambda b, _: b.presign_put(DIGEST)),
}


@FAILURES
@pytest.mark.parametrize("name", list(READS))
def test_a_failed_read_is_the_one_bucket_error(
    bucket: Bucket,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    name: str,
    failure: Callable[..., None],
) -> None:
    bucket.put_bytes(f"objects/{DIGEST}", b"hello")
    operation, read = READS[name]
    monkeypatch.setattr(
        bucket._client, operation, lambda *_a, **_k: failure(), raising=True
    )

    with pytest.raises(BucketUnavailableError) as caught:
        read(bucket, tmp_path / "out")

    assert caught.value.__cause__ is not None
    assert "garage" not in str(caught.value)


def test_a_download_out_of_retries_is_the_one_bucket_error(
    bucket: Bucket, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bucket.put_bytes(f"objects/{DIGEST}", b"hello")

    def exhausted(*_: object) -> None:
        raise RetriesExceededError(OSError("reset"))

    monkeypatch.setattr(bucket._client, "download_file", exhausted)

    with pytest.raises(BucketUnavailableError, match=DIGEST):
        bucket.download(DIGEST, tmp_path / "out")


def test_a_missing_object_is_no_bucket_error(bucket: Bucket, tmp_path: Path) -> None:
    assert bucket.head(DIGEST) is None
    assert bucket.get_bytes(f"objects/{DIGEST}") is None
    with pytest.raises(FileNotFoundError):
        list(bucket.iter_part(Part(DIGEST, 5)))
    with pytest.raises(FileNotFoundError):
        list(bucket.iter_blob(DIGEST))
    with pytest.raises(FileNotFoundError):
        bucket.download(DIGEST, tmp_path / "out")


def test_an_object_gone_between_head_and_download_is_not_found(
    bucket: Bucket, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bucket.put_bytes(f"objects/{DIGEST}", b"hello")

    def gone(*_: object) -> None:
        raise ClientError({"Error": {"Code": "404"}}, "HeadObject")

    monkeypatch.setattr(bucket._client, "download_file", gone)

    with pytest.raises(FileNotFoundError):
        bucket.download(DIGEST, tmp_path / "out")


class _BrokenBody:
    """A body that gives one piece and then loses the connection."""

    def read(self) -> bytes:
        raise ResponseStreamingError(error="connection reset")

    def iter_chunks(self, _size: int) -> Iterator[bytes]:
        yield b"abc"
        raise ResponseStreamingError(error="connection reset")

    def close(self) -> None:
        pass


def test_a_body_that_breaks_is_the_one_bucket_error(
    bucket: Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        bucket._client, "get_object", lambda **_: {"Body": _BrokenBody()}
    )

    with pytest.raises(BucketUnavailableError):
        bucket.get_bytes(f"objects/{DIGEST}")


def test_a_stream_that_breaks_midway_is_the_one_bucket_error(
    bucket: Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        bucket._client, "get_object", lambda **_: {"Body": _BrokenBody()}
    )
    stream = bucket.iter_part(Part(DIGEST, 5))
    assert next(stream) == b"abc"

    with pytest.raises(BucketUnavailableError):
        next(stream)


def test_a_listing_that_fails_on_a_later_page_is_the_one_bucket_error(
    bucket: Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    def pages(**kwargs: object) -> dict[str, object]:
        if "ContinuationToken" in kwargs:
            _unreachable()
        return {"Contents": [], "IsTruncated": True, "NextContinuationToken": "t"}

    monkeypatch.setattr(bucket._client, "list_objects_v2", pages)

    with pytest.raises(BucketUnavailableError):
        bucket.list_objects("objects/")
