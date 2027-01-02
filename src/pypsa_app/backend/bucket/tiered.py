"""The content store over a local directory with the shared bucket behind it."""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import shutil
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

from botocore.exceptions import BotoCoreError, ClientError

from pypsa_app.backend.bucket.client import BucketUnavailableError
from pypsa_app.backend.errors import BlobCorruptError, UnavailableError
from runner.contentstore import DirectoryStore
from runner.plugin.pypsa_app_snapshot import OLD_MTIME_NS

if TYPE_CHECKING:
    from collections.abc import Generator

    from pypsa_app.backend.bucket.client import Bucket
    from runner.contentstore import Fill

logger = logging.getLogger(__name__)


class TieredStore:
    """Reads through to the bucket and writes only to the local tier."""

    def __init__(self, local: DirectoryStore, bucket: Bucket) -> None:
        self.local = local
        self.bucket = bucket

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

    def begin(self, digest: str) -> Fill | None:
        """Claim `digest` locally, pulling it from the bucket under the claim.

        None when it is local or was pulled. The `Fill` otherwise, for the mirror.
        Raises `UnavailableError` when the blob does not fit on the disk.
        """
        got = self.local.begin(digest)
        if got is None:
            return None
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
            # Dated first, so Snakemake never takes a fetched input for a changed one.
            os.utime(dest, ns=(OLD_MTIME_NS, OLD_MTIME_NS))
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
        if got is not None:
            got.close()

    def local_path(self, digest: str) -> Path:
        self._materialize(digest)
        return self.local.local_path(digest)

    def open(self, digest: str) -> BinaryIO:
        self._materialize(digest)
        return self.local.open(digest)

    def stream(self, digest: str, size: int) -> Generator[bytes]:
        """Yield a blob of `size` bytes from the bucket, keeping nothing on the disk.

        The newest piece is held back until the whole blob verified, so a wrong size
        or hash raises `BlobCorruptError` before the final byte. Raises
        `FileNotFoundError` when the bucket does not hold it.
        """
        whole = hashlib.sha256()
        pending: bytes | None = None
        with contextlib.closing(self._bucket_pieces(digest, size)) as pieces:
            for piece in pieces:
                whole.update(piece)
                if pending is not None:
                    yield pending
                pending = piece
        got = whole.hexdigest()
        if got != digest:
            logger.error("Bucket object %s hashes to %s", digest, got)
            msg = f"Stored blob {digest} does not match its hash"
            raise BlobCorruptError(msg, digest)
        if pending is not None:
            yield pending

    def _bucket_pieces(self, digest: str, expected: int) -> Generator[bytes]:
        """Bucket bytes of `digest`, ending on exactly its declared size."""
        total = 0
        with contextlib.closing(self._raw_pieces(digest)) as pieces:
            for piece in pieces:
                total += len(piece)
                if total > expected:
                    break
                yield piece
        if total != expected:
            logger.error("Blob %s has %s bytes, declared %s", digest, total, expected)
            msg = f"Blob {digest} does not have its declared size"
            raise BlobCorruptError(msg, digest)

    def _raw_pieces(self, digest: str) -> Generator[bytes]:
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
            with contextlib.closing(self.bucket.iter_part(part)) as pieces:
                for piece in pieces:
                    seen.update(piece)
                    size += len(piece)
                    yield piece
            # Runs before the next part's first chunk, so the held-back chunk
            # of a bad part is never released.
            if seen.hexdigest() != part.hash or size != part.size:
                logger.error("Part %s of blob %s is corrupt", part.hash, digest)
                msg = f"Part {part.hash} of blob {digest} does not match its hash"
                raise BlobCorruptError(msg, digest)


type Store = DirectoryStore | TieredStore
