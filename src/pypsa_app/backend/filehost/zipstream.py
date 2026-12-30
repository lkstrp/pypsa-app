"""An uncompressed zip64 archive whose layout follows from a manifest.

Local headers carry sizes and CRC-32, so any byte range can be produced without
writing the archive anywhere.
"""

from __future__ import annotations

import hashlib
import json
import logging
import stat
import struct
import time
import zlib
from typing import TYPE_CHECKING, Literal, NamedTuple

from pypsa_app.backend.errors import BlobCorruptError, UnavailableError
from pypsa_app.backend.filehost.manifests import (
    cache_get,
    cache_set,
    get_manifest,
    manifest_digest,
)
from pypsa_app.backend.filehost.sources import (
    OPENERS,
    ManifestGoneError,
    SourceGoneError,
    StreamCutError,
    open_source,
)
from pypsa_app.backend.filehost.tokens import WorkdirRef, ZipSource
from runner.contentstore import is_digest

if TYPE_CHECKING:
    from collections.abc import Generator

    from pypsa_app.backend.filehost.manifests import ZipEntry
    from pypsa_app.backend.filehost.tokens import Source

logger = logging.getLogger(__name__)

CRC_PREFIX = "filehost:crc:"
CRC_TTL = 24 * 3600

_LOCAL_SIG = 0x04034B50
_CENTRAL_SIG = 0x02014B50
_EOCD64_SIG = 0x06064B50
_LOCATOR64_SIG = 0x07064B50
_EOCD_SIG = 0x06054B50
_VERSION = 45
_UTF8_NAMES = 0x0800
_UNIX = 3
_MAX32 = 0xFFFFFFFF
_MAX16 = 0xFFFF
_LOCAL_FIXED = 30
_LOCAL_EXTRA = 20
_CENTRAL_FIXED = 46
_CENTRAL_EXTRA = 28
_EOCD64_SIZE = 56
_LOCATOR64_SIZE = 20
_EOCD_SIZE = 22
_END_SIZE = _EOCD64_SIZE + _LOCATOR64_SIZE + _EOCD_SIZE
_DOS_MIN_YEAR = 1980
_DOS_MAX_YEAR = 2107


class Segment(NamedTuple):
    """One contiguous piece of the archive."""

    kind: Literal["header", "data", "central", "end"]
    entry: int
    offset: int
    size: int


def _name(entry: ZipEntry) -> bytes:
    return entry.path.encode()


def zip_layout(entries: list[ZipEntry]) -> list[Segment]:
    """Return the archive as segments, in order. The total size is `sum(s.size ...)`."""
    segments: list[Segment] = []
    offset = 0
    for i, entry in enumerate(entries):
        header = _LOCAL_FIXED + len(_name(entry)) + _LOCAL_EXTRA
        segments.append(Segment("header", i, offset, header))
        offset += header
        if entry.size:
            segments.append(Segment("data", i, offset, entry.size))
            offset += entry.size
    for i, entry in enumerate(entries):
        record = _CENTRAL_FIXED + len(_name(entry)) + _CENTRAL_EXTRA
        segments.append(Segment("central", i, offset, record))
        offset += record
    segments.append(Segment("end", len(entries), offset, _END_SIZE))
    return segments


def _dos_datetime(mtime_ns: int) -> tuple[int, int]:
    t = time.gmtime(max(mtime_ns, 0) // 1_000_000_000)
    if t.tm_year < _DOS_MIN_YEAR:
        return 0, (1 << 5) | 1
    if t.tm_year > _DOS_MAX_YEAR:
        t = time.gmtime(4_354_819_199)
    return (
        (t.tm_hour << 11) | (t.tm_min << 5) | (t.tm_sec // 2),
        ((t.tm_year - _DOS_MIN_YEAR) << 9) | (t.tm_mon << 5) | t.tm_mday,
    )


def _local_header(entry: ZipEntry, crc: int) -> bytes:
    name = _name(entry)
    dos_time, dos_date = _dos_datetime(entry.mtime_ns)
    fixed = struct.pack(
        "<IHHHHHIIIHH",
        _LOCAL_SIG,
        _VERSION,
        _UTF8_NAMES,
        0,
        dos_time,
        dos_date,
        crc,
        _MAX32,
        _MAX32,
        len(name),
        _LOCAL_EXTRA,
    )
    extra = struct.pack("<HHQQ", 1, 16, entry.size, entry.size)
    return fixed + name + extra


def _central_record(entry: ZipEntry, crc: int, offset: int) -> bytes:
    name = _name(entry)
    dos_time, dos_date = _dos_datetime(entry.mtime_ns)
    mode = stat.S_IFREG | (entry.mode & 0o7777)
    fixed = struct.pack(
        "<IHHHHHHIIIHHHHHII",
        _CENTRAL_SIG,
        (_UNIX << 8) | _VERSION,
        _VERSION,
        _UTF8_NAMES,
        0,
        dos_time,
        dos_date,
        crc,
        _MAX32,
        _MAX32,
        len(name),
        _CENTRAL_EXTRA,
        0,
        0,
        0,
        mode << 16,
        _MAX32,
    )
    extra = struct.pack("<HHQQQ", 1, 24, entry.size, entry.size, offset)
    return fixed + name + extra


def _end_records(count: int, cd_offset: int, cd_size: int) -> bytes:
    eocd64 = struct.pack(
        "<IQHHIIQQQQ",
        _EOCD64_SIG,
        _EOCD64_SIZE - 12,
        (_UNIX << 8) | _VERSION,
        _VERSION,
        0,
        0,
        count,
        count,
        cd_size,
        cd_offset,
    )
    locator = struct.pack("<IIQI", _LOCATOR64_SIG, 0, cd_offset + cd_size, 1)
    eocd = struct.pack("<IHHHHIIH", _EOCD_SIG, 0, 0, _MAX16, _MAX16, _MAX32, _MAX32, 0)
    return eocd64 + locator + eocd


def _crc_key(entry: ZipEntry) -> str:
    source = entry.source
    if source.digest is not None:
        if not is_digest(source.digest):
            msg = f"not a sha256 digest: {source.digest!r}"
            raise ValueError(msg)
        return f"{CRC_PREFIX}{source.digest}:{entry.size}"
    if not isinstance(source, WorkdirRef):
        msg = "a blob source carries a digest"
        raise TypeError(msg)
    material = json.dumps(
        [source.path, source.ino, source.size, source.mtime_ns, source.ctime_ns],
        separators=(",", ":"),
    )
    return CRC_PREFIX + "w" + hashlib.sha256(material.encode()).hexdigest()[:32]


def _cut(entry: ZipEntry, why: str) -> StreamCutError:
    logger.error("zip entry %s cut the stream: %s", entry.path, why)
    return StreamCutError(why)


def _read_entry(entry: ZipEntry, start: int, end: int) -> Generator[bytes]:
    try:
        # `ranged` lands a cold blob in the tier first, since the zip reads it twice.
        opened = open_source(entry.source, ranged=True)
    except SourceGoneError as e:
        raise _cut(entry, "the entry is gone or changed since the link was made") from e
    except BlobCorruptError as e:
        raise _cut(entry, "blob does not match its digest") from e
    except UnavailableError as e:
        raise _cut(entry, e.detail) from e
    pieces = opened.iter_range(start, end)
    try:
        if opened.size != entry.size:
            raise _cut(entry, "the entry size differs from the manifest")
        yield from pieces
    finally:
        pieces.close()
        opened.close()


def _crc_of(entry: ZipEntry) -> int:
    """Return the entry's CRC-32, read once and cached.

    An empty entry is opened too, since only that compares its declared size with the
    real one before the CRC reaches the cache all projects share.

    Blocking: runs in a worker thread.
    """
    key = _crc_key(entry)
    cached = cache_get(key)
    if isinstance(cached, int):
        return cached
    crc = 0
    seen = 0
    for chunk in _read_entry(entry, 0, entry.size - 1):
        crc = zlib.crc32(chunk, crc)
        seen += len(chunk)
    if seen != entry.size:
        raise _cut(entry, "the entry is shorter than the manifest")
    cache_set(key, crc, CRC_TTL)
    return crc


class ZipStream:
    """An `Opened` over a manifest, producing any byte range of the archive."""

    def __init__(self, entries: list[ZipEntry]) -> None:
        self._entries = entries
        self._layout = zip_layout(entries)
        self._offsets: dict[int, int] = {
            s.entry: s.offset for s in self._layout if s.kind == "header"
        }
        self._cd_offset = next(
            s.offset for s in self._layout if s.kind in ("central", "end")
        )
        self.size = sum(s.size for s in self._layout)
        self.head = b"PK\x03\x04" if entries else b"PK\x06\x06"

    def close(self) -> None:
        """Nothing is held between segments."""

    def _bytes(self, seg: Segment) -> bytes:
        if seg.kind == "header":
            entry = self._entries[seg.entry]
            return _local_header(entry, _crc_of(entry))
        if seg.kind == "central":
            entry = self._entries[seg.entry]
            return _central_record(entry, _crc_of(entry), self._offsets[seg.entry])
        return _end_records(
            len(self._entries), self._cd_offset, seg.offset - self._cd_offset
        )

    def iter_range(self, start: int, end: int) -> Generator[bytes]:
        for seg in self._layout:
            last = seg.offset + seg.size - 1
            if last < start:
                continue
            if seg.offset > end:
                break
            lo = max(start, seg.offset) - seg.offset
            hi = min(end, last) - seg.offset
            if seg.kind == "data":
                yield from self._data(self._entries[seg.entry], lo, hi)
            else:
                yield self._bytes(seg)[lo : hi + 1]

    @staticmethod
    def _data(entry: ZipEntry, lo: int, hi: int) -> Generator[bytes]:
        seen = 0
        for chunk in _read_entry(entry, lo, hi):
            seen += len(chunk)
            yield chunk
        if seen != hi - lo + 1:
            raise _cut(entry, "the entry is shorter than the manifest")


def _open_zip(source: Source, _ranged: bool) -> ZipStream:  # noqa: FBT001
    if not isinstance(source, ZipSource):
        raise TypeError(source)
    entries = get_manifest(source.manifest_digest)
    if entries is None:
        msg = "zip manifest expired"
        raise ManifestGoneError(msg)
    if manifest_digest(entries) != source.manifest_digest:
        logger.warning(
            "zip manifest %s does not match its digest", source.manifest_digest
        )
        msg = "zip manifest does not match its digest"
        raise ManifestGoneError(msg)
    stream = ZipStream(entries)
    if stream.size != source.size:
        msg = "zip manifest does not match the signed size"
        raise ManifestGoneError(msg)
    return stream


OPENERS[ZipSource] = _open_zip

__all__ = ["Segment", "ZipStream", "zip_layout"]
