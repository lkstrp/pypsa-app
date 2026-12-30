"""Sources the file host reads from. Blob and zip openers register here."""

from __future__ import annotations

import hashlib
import logging
import os
import stat
import threading
from typing import TYPE_CHECKING, Protocol

from pypsa_app.backend.bucket.tiered import TieredStore
from pypsa_app.backend.errors import BlobCorruptError
from pypsa_app.backend.filehost.display import detect
from pypsa_app.backend.filehost.tokens import BlobSource, WorkdirRef
from pypsa_app.backend.workdir.paths import content_store
from runner.contentstore import Fill

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    from pypsa_app.backend.filehost.tokens import Source
    from runner.contentstore import Store

logger = logging.getLogger(__name__)

CHUNK_SIZE = 64 * 1024
HEAD_BYTES = 1024


class SourceGoneError(Exception):
    """The source is missing or no longer matches what was signed (HTTP 404)."""


class ManifestGoneError(Exception):
    """The zip manifest expired or never existed (HTTP 410)."""


class StreamCutError(Exception):
    """The bytes changed under a running response.

    Raised inside the body so the connection is cut before the last byte.
    """


class Opened(Protocol):
    size: int
    head: bytes

    def iter_range(self, start: int, end: int) -> Generator[bytes]:
        """Bytes `start..end` inclusive. A full read also checks a known digest."""
        ...

    def close(self) -> None: ...


# `ranged` marks a Range request, which verifies a cold blob before the headers go out.
type Opener = Callable[[Source, bool], Opened]
OPENERS: dict[type, Opener] = {}


def open_source(source: Source, *, ranged: bool = False) -> Opened:
    opener = OPENERS.get(type(source))
    if opener is None:
        # Every source type registers one, so a miss is a wiring error, not a 404.
        msg = f"no opener registered for {type(source).__name__}"
        raise NotImplementedError(msg)
    return opener(source, ranged)


def _same_stats(st: os.stat_result, ref: WorkdirRef, head: bytes) -> bool:
    """Whether the file is still the signed one.

    The ctime counts only for bytes a browser may render, which must not reach the
    origin of older ones. It also moves when an opened record hard-links its files.
    """
    if (st.st_ino, st.st_size, st.st_mtime_ns) != (ref.ino, ref.size, ref.mtime_ns):
        return False
    return st.st_ctime_ns == ref.ctime_ns or detect(head) == "other"


class WorkdirFile:
    """A workdir file opened without following a swapped-in link, stats checked."""

    def __init__(self, ref: WorkdirRef) -> None:
        self.ref = ref
        self.size = ref.size
        self._close_lock = threading.Lock()
        try:
            st = os.lstat(ref.path)
            if not stat.S_ISREG(st.st_mode):
                msg = "not a regular file"
                raise SourceGoneError(msg)
            fd = os.open(ref.path, os.O_RDONLY | os.O_NOFOLLOW)
        except OSError as e:
            msg = "file gone"
            raise SourceGoneError(msg) from e
        try:
            opened = os.fstat(fd)
            if (opened.st_dev, opened.st_ino) != (st.st_dev, st.st_ino):
                msg = "the file changed while being opened"
                raise SourceGoneError(msg)  # noqa: TRY301
            self.head = os.pread(fd, HEAD_BYTES, 0)
            if not _same_stats(opened, ref, self.head):
                msg = "the file differs from the signed stats"
                raise SourceGoneError(msg)  # noqa: TRY301
            self._fd = fd
        except BaseException:
            os.close(fd)
            raise

    def close(self) -> None:
        """Close once: a second call must not close a reused fd number."""
        with self._close_lock:
            fd, self._fd = self._fd, -1
        if fd >= 0:
            os.close(fd)

    def _check_stats(self) -> None:
        if not _same_stats(os.fstat(self._fd), self.ref, self.head):
            logger.error("file changed while streaming: %s", self.ref.path)
            msg = "the file changed while streaming"
            raise StreamCutError(msg)

    def iter_range(self, start: int, end: int) -> Generator[bytes]:
        """Skip the digest check on a ranged read but keep the stat checks.

        The last chunk is held back until the digest of a full read matched,
        so a mismatch cuts the connection before the final byte.
        """
        try:
            full = start == 0 and end == self.size - 1
            digest = hashlib.sha256() if full and self.ref.digest is not None else None
            pos = start
            pending: bytes | None = None
            while pos <= end:
                chunk = os.pread(self._fd, min(CHUNK_SIZE, end - pos + 1), pos)
                if not chunk:
                    break
                self._check_stats()
                pos += len(chunk)
                if digest is not None:
                    digest.update(chunk)
                if pending is not None:
                    yield pending
                pending = chunk
            self._check_stats()
            if pos != end + 1:
                msg = "the file is shorter than signed"
                raise StreamCutError(msg)
            if (
                digest is not None
                and self.ref.digest is not None
                and digest.hexdigest() != self.ref.digest.lower()
            ):
                logger.error(
                    "digest mismatch for %s, signed %s", self.ref.path, self.ref.digest
                )
                msg = "digest mismatch"
                raise StreamCutError(msg)
            if pending is not None:
                yield pending
        finally:
            self.close()


def _open_workdir(source: Source, _ranged: bool) -> Opened:  # noqa: FBT001
    if not isinstance(source, WorkdirRef):
        raise TypeError(source)
    return WorkdirFile(source)


OPENERS[WorkdirRef] = _open_workdir


class TierBlob:
    """A blob in the hub tier, already verified when it was pulled in."""

    def __init__(self, store: Store, digest: str) -> None:
        self._close_lock = threading.Lock()
        try:
            self._fd = os.open(store.local_path(digest), os.O_RDONLY)
        except OSError as e:
            msg = "blob gone from the tier"
            raise SourceGoneError(msg) from e
        try:
            self.size = os.fstat(self._fd).st_size
            self.head = os.pread(self._fd, HEAD_BYTES, 0)
        except BaseException:
            os.close(self._fd)
            raise

    def close(self) -> None:
        """Close once: a second call must not close a reused fd number."""
        with self._close_lock:
            fd, self._fd = self._fd, -1
        if fd >= 0:
            os.close(fd)

    def iter_range(self, start: int, end: int) -> Generator[bytes]:
        try:
            pos = start
            while pos <= end:
                chunk = os.pread(self._fd, min(CHUNK_SIZE, end - pos + 1), pos)
                if not chunk:
                    break
                pos += len(chunk)
                yield chunk
        finally:
            self.close()


class ColdBlob:
    """A bucket-only blob streamed through `TieredStore.stream_fill`.

    The head is peeked before the headers go out, which also runs the whole
    check of a blob that fits in the peek. A larger blob streams before its
    digest is known, with the final piece withheld: a mismatch cuts the
    response short of its Content-Length, so no client completes a corrupt
    transfer, but one that consumes bytes as they arrive may already have
    read an unverified prefix. A Range request avoids this by pulling and
    checking the whole blob first.
    """

    def __init__(self, store: TieredStore, digest: str, size: int) -> None:
        self.size = size
        self._stream = store.stream_fill(digest)
        self._buffered: list[bytes] = []
        have = 0
        try:
            while have < HEAD_BYTES:
                piece = next(self._stream, None)
                if piece is None:
                    break
                self._buffered.append(piece)
                have += len(piece)
        except FileNotFoundError as e:
            self._stream.close()
            msg = "blob gone from the bucket"
            raise SourceGoneError(msg) from e
        except BaseException:
            self._stream.close()
            raise
        self.head = b"".join(self._buffered)[:HEAD_BYTES]

    def close(self) -> None:
        self._stream.close()

    def iter_range(self, start: int, end: int) -> Generator[bytes]:
        if (start, end) != (0, self.size - 1):
            msg = "a cold blob is only streamed whole"
            raise ValueError(msg)
        try:
            yield from self._buffered
            self._buffered = []
            yield from self._stream
        except BlobCorruptError as e:
            msg = "blob does not match its digest"
            raise StreamCutError(msg) from e
        finally:
            self._stream.close()


def _check_size(size: int, source: BlobSource) -> None:
    if size != source.size:
        msg = "the blob's size differs from the signed one"
        raise SourceGoneError(msg)


def _tier_blob(store: Store, source: BlobSource) -> TierBlob:
    blob = TierBlob(store, source.digest)
    try:
        _check_size(blob.size, source)
    except SourceGoneError:
        blob.close()
        raise
    return blob


def _open_blob(source: Source, ranged: bool) -> Opened:  # noqa: FBT001
    if not isinstance(source, BlobSource):
        raise TypeError(source)
    digest = source.digest
    store = content_store()
    if not isinstance(store, TieredStore):
        if not store.has(digest):
            msg = "blob not in the store"
            raise SourceGoneError(msg)
        return _tier_blob(store, source)
    if store.holds(digest):
        return _tier_blob(store, source)
    size = store.bucket.head_blob(digest)
    if size is None:
        msg = "blob not in the bucket"
        raise SourceGoneError(msg)
    _check_size(size, source)
    if ranged:
        # Pulls and verifies the whole blob, so a corrupt one is refused here.
        got = store.begin(digest)
        if isinstance(got, Fill):
            got.close()
            msg = "blob not in the bucket"
            raise SourceGoneError(msg)
        return _tier_blob(store, source)
    return ColdBlob(store, digest, size)


OPENERS[BlobSource] = _open_blob
