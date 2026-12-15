"""The content store over a local directory with the shared bucket behind it."""

from __future__ import annotations

import contextlib
import logging
import os
import tempfile
import threading
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

from pypsa_app.backend.errors import BlobCorruptError
from runner.contentstore import Busy, DirectoryStore, Fill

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
        return self.local.has(digest) or self.bucket.head_blob(digest) is not None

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
        """
        got = self.local.begin(digest, wait=wait)
        if not isinstance(got, Fill):
            return got
        try:
            if self.bucket.head_blob(digest) is None or not self._pull(digest):
                return got
        except BaseException:
            got.close()
            raise
        got.close()
        return None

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
            got = self.local.put(dest, move=True, expect=digest)
        finally:
            with contextlib.suppress(FileNotFoundError):
                dest.unlink()
        if got != digest:
            logger.error("Bucket object %s hashes to %s", digest, got)
            msg = f"Stored blob {digest} does not match its hash"
            raise BlobCorruptError(msg, digest)
        return True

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
        """Yield a bucket-only blob while writing it to the tier.

        Raises `BlobCorruptError` (from `Bucket.iter_blob`) on a mismatch and
        `FileNotFoundError` when the bucket does not hold it.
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
            pull = _FillThread(self, digest, got)
        except BaseException:
            got.close()
            raise
        try:
            yield from pull.follow()
        finally:
            pull.cancel()

    def _stream_unclaimed(self, digest: str) -> Iterator[bytes]:
        pending: bytes | None = None
        for piece in self._bucket_pieces(digest):
            if pending is not None:
                yield pending
            pending = piece
        if pending is not None:
            yield pending

    def _bucket_pieces(self, digest: str) -> Iterator[bytes]:
        """Bucket bytes of `digest`, ending on exactly its declared size."""
        expected = self.bucket.head_blob(digest)
        if expected is None:
            msg = f"blob {digest} is not in the bucket"
            raise FileNotFoundError(msg)
        total = 0
        for piece in self.bucket.iter_blob(digest):
            total += len(piece)
            if total > expected:
                break
            yield piece
        if total != expected:
            logger.error("Blob %s has %s bytes, declared %s", digest, total, expected)
            msg = f"Blob {digest} does not have its declared size"
            raise BlobCorruptError(msg, digest)


class _FillThread:
    """Pulls a bucket blob into a temp file under a `Fill` claim, off the client.

    `follow` yields the verified-so-far bytes, holding back the newest piece until
    the blob is verified. `cancel` only signals the thread, so it suits the event loop.
    """

    def __init__(self, store: TieredStore, digest: str, fill: Fill) -> None:
        self._store = store
        self._digest = digest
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
        error: BaseException | None = None
        try:
            written = 0
            for piece in self._store._bucket_pieces(self._digest):  # noqa: SLF001
                if self._stop:
                    return
                self._out.write(piece)
                self._out.flush()
                written += len(piece)
                with self._cond:
                    self._safe = written - len(piece)
                    self._cond.notify_all()
            if self._stop:
                return
            self._out.close()
            self._store.local.put(self._tmp, move=True, expect=self._digest)
            with self._cond:
                self._safe = written
                self._done = True
                self._cond.notify_all()
        except BaseException as e:  # noqa: BLE001
            error = e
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
                    try:
                        self._fill.close()
                    finally:
                        # Raised to the follower only once the temp file and
                        # the claim are gone.
                        if error is not None:
                            with self._cond:
                                self._error = error
                                self._cond.notify_all()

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
