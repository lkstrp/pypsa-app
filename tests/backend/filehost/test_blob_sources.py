"""Blob sources in the file host: hub tier, cold bucket and chunked blobs."""

from __future__ import annotations

import hashlib
import os
import sys
import time
from typing import TYPE_CHECKING

import boto3
import pytest
from moto import mock_aws

from pypsa_app.backend import bucket as bucket_pkg
from pypsa_app.backend import settings as settings_module
from pypsa_app.backend.bucket.client import Bucket
from pypsa_app.backend.bucket.tiered import TieredStore
from pypsa_app.backend.filehost import sources
from pypsa_app.backend.filehost.tokens import BlobSource, Claims, link_url
from pypsa_app.backend.workdir.paths import content_store, local_store
from tests.backend.filehost.helpers import KEY, get, make_client
from tests.support.bucket import put_chunked

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from runner.contentstore import DirectoryStore

NAME = "store"
BASE = "https://files.example.org"
DATA = os.urandom(20_000)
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
    """The hub tier under a fresh store dir, with no bucket configured."""
    settings_module.install_overrides(store={"local_dir": str(tmp_path / "store")})
    bucket_pkg.client.install(None)
    return local_store()


@pytest.fixture
def tiered(local: DirectoryStore, bucket: Bucket) -> TieredStore:
    bucket_pkg.client.install(bucket)
    store = content_store()
    assert isinstance(store, TieredStore)
    return store


def publish(bucket: Bucket, data: bytes, *, as_digest: str | None = None) -> str:
    digest = as_digest or hashlib.sha256(data).hexdigest()
    bucket.put_bytes(f"objects/{digest}", data)
    return digest


def url(digest: str, size: int, as_: str = "download") -> str:
    claims = Claims(
        BlobSource(digest, size),
        as_,  # type: ignore[arg-type]
        "blob.bin",
        int(time.time()) + 300,
    )
    return link_url(BASE, claims, [KEY])


def test_tier_blob_full_and_ranged(tiered: TieredStore, tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.write_bytes(DATA)
    tiered.put(src)
    c = make_client(base=BASE)
    link = url(DIGEST, len(DATA))
    r = get(c, link)
    assert r.status_code == 200
    assert r.content == DATA
    r = get(c, link, range="bytes=10-99")
    assert r.status_code == 206
    assert r.content == DATA[10:100]


def test_cold_blob_streams_then_is_in_the_tier(
    tiered: TieredStore, bucket: Bucket
) -> None:
    publish(bucket, DATA)
    r = get(make_client(base=BASE), url(DIGEST, len(DATA)))
    assert r.content == DATA
    assert tiered.holds(DIGEST)


def test_cold_blob_with_wrong_bytes_is_cut_and_not_kept(
    tiered: TieredStore, bucket: Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys.modules[Bucket.__module__], "_READ_CHUNK", 1024)
    bad = b"x" * 5000
    publish(bucket, bad, as_digest=DIGEST)
    c = make_client(base=BASE)
    # Larger than the head peek, so it is cut after the headers went out.
    with pytest.raises(sources.StreamCutError):
        get(c, url(DIGEST, len(bad)))
    assert not tiered.holds(DIGEST)
    assert list(tiered.tmp_dir().glob("*")) == []


def test_cold_range_pulls_the_whole_blob(tiered: TieredStore, bucket: Bucket) -> None:
    publish(bucket, DATA)
    r = get(make_client(base=BASE), url(DIGEST, len(DATA)), range="bytes=5-14")
    assert r.status_code == 206
    assert r.content == DATA[5:15]
    assert tiered.holds(DIGEST)


def test_cold_range_on_a_corrupt_blob_is_502(
    tiered: TieredStore, bucket: Bucket, caplog: pytest.LogCaptureFixture
) -> None:
    publish(bucket, b"y" * 3000, as_digest=DIGEST)
    r = get(make_client(base=BASE), url(DIGEST, 3000), range="bytes=0-9")
    assert r.status_code == 502
    assert r.text == "blob_corrupt"
    assert DIGEST in caplog.text
    assert not tiered.holds(DIGEST)


def test_cold_full_small_corrupt_blob_is_502(
    tiered: TieredStore, bucket: Bucket
) -> None:
    publish(bucket, b"y" * 300, as_digest=DIGEST)
    r = get(make_client(base=BASE), url(DIGEST, 300))
    assert r.status_code == 502
    assert r.text == "blob_corrupt"


def test_missing_blob_is_404(tiered: TieredStore) -> None:
    r = get(make_client(base=BASE), url(DIGEST, 10))
    assert r.status_code == 404


def test_no_bucket_tier_miss_is_404(local: DirectoryStore) -> None:
    assert not isinstance(content_store(), TieredStore)
    r = get(make_client(base=BASE), url(DIGEST, 10))
    assert r.status_code == 404


def test_busy_claim_streams_without_a_tier_write(
    tiered: TieredStore, bucket: Bucket
) -> None:
    publish(bucket, DATA)
    holder = tiered.local.begin(DIGEST)
    try:
        r = get(make_client(base=BASE), url(DIGEST, len(DATA)))
        assert r.content == DATA
        assert not tiered.holds(DIGEST)
    finally:
        holder.close()  # type: ignore[union-attr]


def test_chunked_blob_is_assembled(tiered: TieredStore, bucket: Bucket) -> None:
    parts = [os.urandom(3000), os.urandom(3000), os.urandom(500)]
    digest = put_chunked(bucket, parts)
    r = get(make_client(base=BASE), url(digest, 6500))
    assert r.content == b"".join(parts)
    assert tiered.holds(digest)


def test_corrupt_part_cuts_the_stream(
    tiered: TieredStore, bucket: Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys.modules[Bucket.__module__], "_READ_CHUNK", 1024)
    parts = [os.urandom(3000), os.urandom(3000), os.urandom(3000)]
    digest = put_chunked(bucket, parts)
    middle = hashlib.sha256(parts[1]).hexdigest()
    bucket.put_bytes(f"objects/{middle}", b"z" * 3000)
    with pytest.raises(sources.StreamCutError):
        get(make_client(base=BASE), url(digest, 9000))
    assert not tiered.holds(digest)


def test_closing_a_source_twice_leaves_a_reused_fd_alone(tmp_path: Path) -> None:
    from pypsa_app.backend.filehost.tokens import WorkdirRef

    f = tmp_path / "f"
    f.write_bytes(b"hello")
    st = f.stat()
    ref = WorkdirRef(str(f), st.st_ino, st.st_size, st.st_mtime_ns, "")
    other = tmp_path / "o"
    other.write_bytes(b"x")
    store_dir = tmp_path / "blobs"
    store_dir.mkdir()
    (store_dir / "d").write_bytes(b"blob")
    stores = type("S", (), {"local_path": lambda _s, _d: store_dir / "d"})()
    for opened in (sources.WorkdirFile(ref), sources.TierBlob(stores, "d")):
        opened.close()
        fd = os.open(other, os.O_RDONLY)
        try:
            opened.close()
            assert os.pread(fd, 1, 0) == b"x"
        finally:
            os.close(fd)
