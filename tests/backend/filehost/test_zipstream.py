"""Folder zips: layout, CRC, Range and the manifest store."""

from __future__ import annotations

import hashlib
import io
import itertools
import os
import time
import zipfile
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend import bucket as bucket_pkg
from pypsa_app.backend import cache as cache_module
from pypsa_app.backend import settings as settings_module
from pypsa_app.backend.filehost import manifests, sources, zipstream
from pypsa_app.backend.filehost.manifests import (
    ZipEntry,
    get_manifest,
    put_manifest,
)
from pypsa_app.backend.filehost.sources import StreamCutError
from pypsa_app.backend.filehost.tokens import (
    BlobSource,
    Claims,
    WorkdirRef,
    ZipSource,
    link_url,
)
from pypsa_app.backend.filehost.zipstream import zip_layout
from pypsa_app.backend.workdir.paths import local_store
from tests.backend.filehost.helpers import BASE, KEY, get, make_client

if TYPE_CHECKING:
    from runner.contentstore import DirectoryStore


class FakeCache:
    def __init__(self) -> None:
        self.data: dict[str, object] = {}
        self.ttls: dict[str, int] = {}

    def get(self, key: str) -> object:
        return self.data.get(key)

    def set(self, key: str, value: object, ttl: int) -> bool:
        self.data[key] = value
        self.ttls[key] = ttl
        return True


@pytest.fixture
def cache() -> FakeCache:
    fake = FakeCache()
    cache_module.service.install(fake)
    return fake


@pytest.fixture
def store(tmp_path: Path) -> DirectoryStore:
    """The hub tier under a fresh store dir, with no bucket configured."""
    settings_module.install_overrides(store={"local_dir": str(tmp_path / "store")})
    bucket_pkg.holder.install(None)
    return local_store()


BLOB = os.urandom(5000)
WORK = os.urandom(3000)


def entries_for(tmp_path: Path, store: DirectoryStore) -> list[ZipEntry]:
    src = tmp_path / "blob.bin"
    src.write_bytes(BLOB)
    store.put(src)
    work = tmp_path / "work.txt"
    work.write_bytes(WORK)
    st = work.stat()
    ref = WorkdirRef(
        str(work), st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns, None
    )
    empty = tmp_path / "empty"
    empty.write_bytes(b"")
    est = empty.stat()
    eref = WorkdirRef(str(empty), est.st_ino, 0, est.st_mtime_ns, est.st_ctime_ns, None)
    return [
        ZipEntry(
            "d/a.bin",
            0o644,
            len(BLOB),
            1_700_000_000_000_000_000,
            BlobSource(hashlib.sha256(BLOB).hexdigest(), len(BLOB)),
        ),
        ZipEntry("d/sub/é.txt", 0o755, st.st_size, st.st_mtime_ns, ref),
        ZipEntry("d/empty", 0o644, 0, est.st_mtime_ns, eref),
    ]


def zip_url(entries: list[ZipEntry], ttl: int = 5400) -> tuple[str, int]:
    digest, total = put_manifest(entries, ttl)
    claims = Claims(ZipSource(digest, total), "zip", "d.zip", int(time.time()) + 300)
    return link_url(BASE, claims, [KEY]), total


def test_the_zip_opens_and_matches_the_bytes(
    tmp_path: Path, store: DirectoryStore, cache: FakeCache
) -> None:
    entries = entries_for(tmp_path, store)
    url, total = zip_url(entries)

    res = get(make_client(), url)

    assert res.status_code == 200
    assert res.headers["content-length"] == str(total) == str(len(res.content))
    with zipfile.ZipFile(io.BytesIO(res.content)) as z:
        assert z.testzip() is None
        assert z.namelist() == ["d/a.bin", "d/sub/é.txt", "d/empty"]
        assert z.read("d/a.bin") == BLOB
        assert z.read("d/sub/é.txt") == WORK
        assert z.read("d/empty") == b""
        assert z.getinfo("d/sub/é.txt").external_attr >> 16 == 0o100755
        assert all(i.compress_type == zipfile.ZIP_STORED for i in z.infolist())


def test_the_layout_total_is_the_sum_of_its_segments(
    tmp_path: Path, store: DirectoryStore
) -> None:
    entries = entries_for(tmp_path, store)
    segments = zip_layout(entries)

    assert sum(s.size for s in segments) == zipstream.ZipStream(entries).size
    assert zip_layout([])[0].kind == "end"


def test_a_range_over_the_middle_and_the_central_directory_adds_up(
    tmp_path: Path, store: DirectoryStore, cache: FakeCache
) -> None:
    entries = entries_for(tmp_path, store)
    url, total = zip_url(entries)
    client = make_client()
    full = get(client, url).content
    central = next(s for s in zip_layout(entries) if s.kind == "central")
    cuts = [0, 100, 2500, central.offset + 7, total]

    parts = []
    for lo, hi in itertools.pairwise(cuts):
        res = get(client, url, range=f"bytes={lo}-{hi - 1}")
        assert res.status_code == 206
        assert res.headers["content-range"] == f"bytes {lo}-{hi - 1}/{total}"
        parts.append(res.content)

    assert b"".join(parts) == full
    tail = get(client, url, range=f"bytes={central.offset}-")
    assert tail.content == full[central.offset :]


def test_a_changed_workdir_entry_cuts_the_stream(
    tmp_path: Path, store: DirectoryStore, cache: FakeCache
) -> None:
    entries = entries_for(tmp_path, store)
    _url, total = zip_url(entries)
    ref = entries[1].source
    assert isinstance(ref, WorkdirRef)
    with Path(ref.path).open("ab") as f:
        f.write(b"more")

    got = bytearray()

    def drain() -> None:
        for chunk in zipstream.ZipStream(entries).iter_range(0, total - 1):
            got.extend(chunk)

    with pytest.raises(StreamCutError):
        drain()

    assert 0 < len(got) < total


def test_a_missing_manifest_is_410(
    tmp_path: Path, store: DirectoryStore, cache: FakeCache
) -> None:
    entries = entries_for(tmp_path, store)
    url, _total = zip_url(entries)
    cache.data.clear()
    manifests._memory._items.clear()

    assert get(make_client(), url).status_code == 410


def test_the_manifest_is_stored_by_digest_with_the_ttl(
    tmp_path: Path, store: DirectoryStore, cache: FakeCache
) -> None:
    entries = entries_for(tmp_path, store)

    digest, total = put_manifest(entries, 5400)

    assert cache.ttls[f"filehost:zip:{digest}"] == 5400
    assert get_manifest(digest) == entries
    assert digest == put_manifest(entries, 5400)[0]
    assert total == zipstream.ZipStream(entries).size


def test_without_a_cache_service_the_manifest_lives_in_process(
    tmp_path: Path, store: DirectoryStore
) -> None:
    from pypsa_app.backend.cache import DummyCacheService

    cache_module.service.install(DummyCacheService())
    entries = entries_for(tmp_path, store)

    digest, _ = put_manifest(entries, 60)

    assert get_manifest(digest) == entries
    assert get_manifest("0" * 64) is None


def test_the_crc_is_cached_by_digest(
    tmp_path: Path, store: DirectoryStore, cache: FakeCache
) -> None:
    entries = entries_for(tmp_path, store)
    digest = hashlib.sha256(BLOB).hexdigest()

    stream = zipstream.ZipStream(entries)
    b"".join(stream.iter_range(0, stream.size - 1))

    assert f"filehost:crc:{digest}:{len(BLOB)}" in cache.data
    assert sum(k.startswith("filehost:crc:w") for k in cache.data) == 2


def _drain(entries: list[ZipEntry]) -> bytes:
    stream = zipstream.ZipStream(entries)
    return b"".join(stream.iter_range(0, stream.size - 1))


def _crcs(cache: FakeCache) -> dict[str, object]:
    return {k: v for k, v in cache.data.items() if k.startswith("filehost:crc:")}


@pytest.mark.parametrize("kind", ["blob", "workdir"])
def test_a_forged_empty_entry_leaves_the_crc_cache_unchanged(
    tmp_path: Path, store: DirectoryStore, cache: FakeCache, kind: str
) -> None:
    blob, _work, empty = entries_for(tmp_path, store)
    digest = hashlib.sha256(BLOB).hexdigest()
    source = BlobSource(digest, 0)
    if kind == "workdir":
        # An empty file whose walk state entry names another project's blob.
        assert isinstance(empty.source, WorkdirRef)
        source = replace(empty.source, digest=digest)

    with pytest.raises(StreamCutError):
        _drain([ZipEntry("d/a.bin", 0o644, 0, blob.mtime_ns, source)])

    assert _crcs(cache) == {}
    with zipfile.ZipFile(io.BytesIO(_drain([blob]))) as z:
        assert z.testzip() is None
        assert z.read("d/a.bin") == BLOB


def test_an_empty_blob_zips(
    tmp_path: Path, store: DirectoryStore, cache: FakeCache
) -> None:
    src = tmp_path / "none"
    src.write_bytes(b"")
    store.put(src)
    digest = hashlib.sha256(b"").hexdigest()

    data = _drain(
        [ZipEntry("e", 0o644, 0, 1_700_000_000 * 10**9, BlobSource(digest, 0))]
    )

    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert z.testzip() is None
        assert z.read("e") == b""


def test_a_cached_crc_is_not_used_for_another_size(
    tmp_path: Path, store: DirectoryStore, cache: FakeCache
) -> None:
    blob = entries_for(tmp_path, store)[0]
    _drain([blob])
    cached = _crcs(cache)
    size = len(BLOB) - 1
    digest = hashlib.sha256(BLOB).hexdigest()

    with pytest.raises(StreamCutError):
        # The first local header alone, which needs only the CRC.
        next(
            zipstream.ZipStream(
                [replace(blob, size=size, source=BlobSource(digest, size))]
            ).iter_range(0, 10)
        )

    assert _crcs(cache) == cached


@pytest.mark.parametrize("digest", ["evil.example#", ""], ids=repr)
def test_a_non_digest_never_becomes_a_crc_key(
    tmp_path: Path, store: DirectoryStore, cache: FakeCache, digest: str
) -> None:
    work = entries_for(tmp_path, store)[1]
    assert isinstance(work.source, WorkdirRef)

    with pytest.raises(ValueError, match="digest"):
        _drain([replace(work, source=replace(work.source, digest=digest))])

    assert _crcs(cache) == {}


def test_an_unregistered_source_type_fails_loudly() -> None:
    with pytest.raises(NotImplementedError):
        sources.open_source(object())


def test_a_stream_is_closed_in_a_worker_thread_even_when_abandoned() -> None:
    import asyncio
    import threading

    from pypsa_app.backend.filehost.app import _stream

    closed_in: list[threading.Thread] = []

    class Fake:
        size = 0
        head = b""

        def close(self) -> None:
            closed_in.append(threading.current_thread())

    def pieces():
        try:
            yield b"a"
            yield b"b"
        finally:
            closed_in.append(threading.current_thread())

    async def run() -> None:
        stream = _stream(pieces(), Fake())
        assert await anext(stream) == b"a"
        await stream.aclose()

    asyncio.run(run())

    assert len(closed_in) == 2
    assert threading.main_thread() not in closed_in


def test_the_in_process_fallback_stays_within_its_limit() -> None:
    mem = manifests._Memory(limit=3)

    for i in range(5):
        mem.set(f"k{i}", i, 60 + i)

    assert len(mem._items) == 3
    assert mem.get("k0") is None
    assert mem.get("k4") == 4


def test_a_swapped_manifest_of_the_same_size_is_refused(
    tmp_path: Path, store: DirectoryStore, cache: FakeCache
) -> None:
    entries = entries_for(tmp_path, store)
    url, _total = zip_url(entries)
    other = tmp_path / "other.txt"
    other.write_bytes(os.urandom(len(WORK)))
    ost = other.stat()
    swapped = [
        entries[0],
        ZipEntry(
            entries[1].path,
            entries[1].mode,
            ost.st_size,
            entries[1].mtime_ns,
            WorkdirRef(
                str(other),
                ost.st_ino,
                ost.st_size,
                ost.st_mtime_ns,
                ost.st_ctime_ns,
                None,
            ),
        ),
        entries[2],
    ]
    key = next(iter(cache.data))
    cache.data[key] = manifests._to_json(swapped)

    res = get(make_client(), url)

    assert res.status_code == 410, "a Redis writer swapped the grant's contents"
