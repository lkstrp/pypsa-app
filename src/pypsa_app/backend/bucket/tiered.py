"""The content store over a local directory with the shared bucket behind it."""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import shutil
import tempfile
import threading
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

from botocore.exceptions import BotoCoreError, ClientError

from pypsa_app.backend.bucket.client import BucketUnavailableError
from pypsa_app.backend.errors import BlobCorruptError, UnavailableError
from runner.contentstore import Busy, DirectoryStore, Fill
from runner.plugin.pypsa_app_snapshot import OLD_MTIME_NS

if TYPE_CHECKING:
    from collections.abc import Generator, Iterator

    from pypsa_app.backend.bucket.client import Bucket

logger = logging.getLogger(__name__)

_READ_CHUNK = 64 * 1024


class TieredStore:
    """`Store` reading through to the bucket and writing only to the local tier."""

    def __init__(self, local: DirectoryStore, bucket: Bucket) -> None:
        self.local = local
        self.bucket = bucket

    @property
    def shared(self) -> bool:
        return True

    def has(self, digest: str) -> bool:
        """Raise BucketUnavailableError when the bucket cannot answer."""
        if self.local.has(digest):
            return True
        try:
            return self.bucket.head_blob(digest) is not None
        except (ClientError, BotoCoreError) as exc:
            msg = f"the bucket could not head {digest}"
            raise BucketUnavailableError(msg) from exc

    def holds(self, digest: str) -> bool:
        return self.local.has(digest)

    def size(self, digest: str) -> int | None:
        size = self.local.size(digest)
        return size if size is not None else self.bucket.head_blob(digest)

    def put(self, src: Path, *, move: bool = False, expect: str | None = None) -> str:
        return self.local.put(src, move=move, expect=expect)

    def tmp_dir(self) -> Path:
        return self.local.tmp_dir()

    def begin(self, digest: str, *, wait: bool = True) -> Fill | Busy | None:
        """Claim `digest` locally, pulling it from the bucket under the claim.

        None when it is local or was pulled. The `Fill` otherwise, for the mirror.
        Raises `UnavailableError` when the blob does not fit on the disk.
        """
        got = self.local.begin(digest, wait=wait)
        if not isinstance(got, Fill):
            return got
        try:
            size = self.bucket.head_blob(digest)
            if size is None:
                return got
            self._check_free_space(size)
            if not self._pull(digest):
                return got
        except BaseException:
            got.close()
            raise
        got.close()
        return None

    def _check_free_space(self, size: int) -> None:
        scratch = self.tmp_dir()
        scratch.mkdir(parents=True, exist_ok=True)
        if size > shutil.disk_usage(scratch).free:
            msg = "the hub has no free space for this file"
            raise UnavailableError(msg)

    def _head_size(self, digest: str) -> int:
        size = self.bucket.head_blob(digest)
        if size is None:
            msg = f"blob {digest} is not in the bucket"
            raise FileNotFoundError(msg)
        return size

    def _pull(self, digest: str) -> bool:
        scratch = self.local.tmp_dir()
        scratch.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=scratch, delete=False) as handle:
            dest = Path(handle.name)
        try:
            try:
                self.bucket.download(digest, dest)
            except FileNotFoundError:
                logger.warning(
                    "Bucket object %s is missing or has a missing part, ignoring it",
                    digest,
                )
                return False
            got = self._land(dest, digest)
        finally:
            with contextlib.suppress(FileNotFoundError):
                dest.unlink()
        if got != digest:
            logger.error("Bucket object %s hashes to %s", digest, got)
            msg = f"Stored blob {digest} does not match its hash"
            raise BlobCorruptError(msg, digest)
        return True

    def _land(self, tmp: Path, digest: str) -> str:
        """Move a finished download into the tier and return the hash of its bytes.

        It is dated `OLD_MTIME_NS` first, so Snakemake never takes a fetched input
        for a changed one.
        """
        os.utime(tmp, ns=(OLD_MTIME_NS, OLD_MTIME_NS))
        return self.local.put(tmp, move=True, expect=digest)

    def _materialize(self, digest: str) -> None:
        if self.local.has(digest):
            return
        got = self.begin(digest)
        if isinstance(got, Fill):
            got.close()

    def local_path(self, digest: str) -> Path:
        self._materialize(digest)
        return self.local.local_path(digest)

    def open(self, digest: str) -> BinaryIO:
        self._materialize(digest)
        return self.local.open(digest)

    def stream_fill(self, digest: str) -> Generator[bytes]:
        """Yield a bucket-only blob while hashing it and writing it to the tier.

        The newest piece is held back until the whole blob verified, so a mismatch
        raises `BlobCorruptError` before the final byte. Raises `FileNotFoundError`
        when the bucket does not hold it, and `UnavailableError` when it does not
        fit on the disk.
        """
        got = self.local.begin(digest, wait=False)
        if got is None:
            with self.local.open(digest) as handle:
                yield from iter(lambda: handle.read(_READ_CHUNK), b"")
            return
        if not isinstance(got, Fill):
            yield from self._stream_unclaimed(digest)
            return
        try:
            size = self._head_size(digest)
            self._check_free_space(size)
            pull = _FillThread(self, digest, size, got)
        except BaseException:
            got.close()
            raise
        try:
            yield from pull.follow()
        finally:
            pull.cancel()

    def _stream_unclaimed(self, digest: str) -> Iterator[bytes]:
        whole = hashlib.sha256()
        pending: bytes | None = None
        for piece in self._bucket_pieces(digest, self._head_size(digest)):
            whole.update(piece)
            if pending is not None:
                yield pending
            pending = piece
        self._check_whole(digest, whole.hexdigest())
        if pending is not None:
            yield pending

    @staticmethod
    def _check_whole(digest: str, got: str) -> None:
        if got != digest:
            logger.error("Bucket object %s hashes to %s", digest, got)
            msg = f"Stored blob {digest} does not match its hash"
            raise BlobCorruptError(msg, digest)

    def _bucket_pieces(self, digest: str, expected: int) -> Iterator[bytes]:
        """Bucket bytes of `digest`, ending on exactly its declared size."""
        total = 0
        for piece in self._raw_pieces(digest):
            total += len(piece)
            if total > expected:
                break
            yield piece
        if total != expected:
            logger.error("Blob %s has %s bytes, declared %s", digest, total, expected)
            msg = f"Blob {digest} does not have its declared size"
            raise BlobCorruptError(msg, digest)

    def _raw_pieces(self, digest: str) -> Iterator[bytes]:
        if self.bucket.head(digest) is not None:
            yield from self.bucket.iter_blob(digest)
            return
        chunks = self.bucket.chunk_list(digest)
        if chunks is None:
            msg = f"blob {digest} is not in the bucket"
            raise FileNotFoundError(msg)
        for part in chunks.parts:
            seen = hashlib.sha256()
            size = 0
            for piece in self.bucket.iter_part(part):
                seen.update(piece)
                size += len(piece)
                yield piece
            # Runs before the next part's first chunk, so the held-back chunk
            # of a bad part is never released.
            if seen.hexdigest() != part.hash or size != part.size:
                logger.error("Part %s of blob %s is corrupt", part.hash, digest)
                msg = f"Part {part.hash} of blob {digest} does not match its hash"
                raise BlobCorruptError(msg, digest)


class _FillThread:
    """Pulls a bucket blob into a temp file under a `Fill` claim, off the client.

    `follow` yields the verified-so-far bytes, holding back the newest piece until
    the blob is verified. `cancel` only signals the thread, so it suits the event loop.
    """

    def __init__(self, store: TieredStore, digest: str, size: int, fill: Fill) -> None:
        self._store = store
        self._digest = digest
        self._size = size
        self._fill = fill
        scratch = store.local.tmp_dir()
        scratch.mkdir(parents=True, exist_ok=True)
        self._cond = threading.Condition()
        self._safe = 0
        self._done = False
        self._error: BaseException | None = None
        self._stop = False
        fd, name = tempfile.mkstemp(dir=scratch)
        self._tmp = Path(name)
        opened: list[BinaryIO] = []
        try:
            self._out: BinaryIO = os.fdopen(fd, "wb")
            opened.append(self._out)
            self._reader: BinaryIO = self._tmp.open("rb")
            opened.append(self._reader)
            self._thread = threading.Thread(
                target=self._run, name="blob-fill", daemon=True
            )
            self._thread.start()
        except BaseException:
            if not opened:
                os.close(fd)
            for handle in opened:
                handle.close()
            self._tmp.unlink(missing_ok=True)
            raise

    def _run(self) -> None:
        try:
            whole = hashlib.sha256()
            written = 0
            pieces = self._store._bucket_pieces(self._digest, self._size)  # noqa: SLF001
            for piece in pieces:
                if self._stop:
                    return
                whole.update(piece)
                self._out.write(piece)
                self._out.flush()
                written += len(piece)
                with self._cond:
                    self._safe = written - len(piece)
                    self._cond.notify_all()
            if self._stop:
                return
            self._store._check_whole(self._digest, whole.hexdigest())  # noqa: SLF001
            self._out.close()
            self._store._land(self._tmp, self._digest)  # noqa: SLF001
            with self._cond:
                self._safe = written
                self._done = True
                self._cond.notify_all()
        except BaseException as e:  # noqa: BLE001
            with self._cond:
                self._error = e
                self._cond.notify_all()
        finally:
            # Each step is guarded so a failed close cannot keep the claim.
            try:
                with contextlib.suppress(OSError):
                    self._out.close()
            finally:
                try:
                    with contextlib.suppress(OSError):
                        self._tmp.unlink()
                finally:
                    self._fill.close()

    def _ready(self, pos: int) -> bool:
        return self._error is not None or self._done or self._safe > pos

    def follow(self) -> Iterator[bytes]:
        pos = 0
        while True:
            with self._cond:
                self._cond.wait_for(partial(self._ready, pos))
                error = self._error
                limit = self._safe
                done = self._done
            # Bytes already safe go out before an error, so where the stream
            # breaks never depends on how far the thread ran ahead.
            while pos < limit:
                chunk = self._reader.read(min(_READ_CHUNK, limit - pos))
                if not chunk:
                    break
                pos += len(chunk)
                yield chunk
            if error is not None:
                raise error
            if done and pos >= limit:
                return

    def cancel(self) -> None:
        self._stop = True
        self._reader.close()
