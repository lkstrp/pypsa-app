"""Seed a bucket with chunked blobs, wrap one to fail, evict the hub's local copies."""

import hashlib
import threading
import time
from typing import Any

from pypsa_app.backend.bucket.client import Bucket, ChunkList, Part
from pypsa_app.backend.workdir.paths import local_store


def put_chunked(bucket: Bucket, parts: list[bytes]) -> str:
    """Store `parts` as a chunked blob, returning the digest of their concatenation."""
    digest = hashlib.sha256(b"".join(parts)).hexdigest()
    for part in parts:
        bucket.put_bytes(f"objects/{hashlib.sha256(part).hexdigest()}", part)
    bucket.write_chunk_list(
        digest,
        ChunkList(
            size=sum(len(p) for p in parts),
            part_size=max(len(p) for p in parts),
            parts=tuple(Part(hashlib.sha256(p).hexdigest(), len(p)) for p in parts),
        ),
    )
    return digest


class WrappedBucket:
    """A bucket that hands every call to ``real``; subclasses override the ones
    they change."""

    def __init__(self, real: Bucket) -> None:
        self._real = real

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


class FailingBucket(WrappedBucket):
    """``real`` with ``method`` raising ``OSError(message)``, as a bucket outage does.

    Only the calls for ``digests`` fail when given, else every one. ``refused``
    counts the failed calls.
    """

    def __init__(
        self,
        real: Bucket,
        method: str,
        *,
        digests: list[str] | None = None,
        message: str = "bucket down",
    ) -> None:
        super().__init__(real)
        self._method = method
        self._digests = digests
        self._message = message
        self.refused = 0

    def __getattr__(self, name: str) -> Any:
        if name != self._method:
            return super().__getattr__(name)
        real = getattr(self._real, name)

        def fail(digest: str, *a: object, **k: object) -> Any:
            if self._digests is not None and digest not in self._digests:
                return real(digest, *a, **k)
            self.refused += 1
            raise OSError(self._message)

        return fail


class PeakBucket(WrappedBucket):
    """``real`` recording in ``peak`` how many calls of ``method`` ran at once."""

    def __init__(self, real: Bucket, method: str) -> None:
        super().__init__(real)
        self._method = method
        self._call = getattr(real, method)
        self._lock = threading.Lock()
        self._running = 0
        self.peak = 0

    def __getattr__(self, name: str) -> Any:
        if name != self._method:
            return super().__getattr__(name)
        return self._count

    def _count(self, digest: str) -> Any:
        with self._lock:
            self._running += 1
            self.peak = max(self.peak, self._running)
        try:
            time.sleep(0.001)  # long enough for a concurrent caller to arrive
            return self._call(digest)
        finally:
            with self._lock:
                self._running -= 1


def evict_local(digests: list[str]) -> None:
    """Drop the blobs from the hub's local tier, so a read goes to the bucket."""
    for digest in digests:
        local_store().local_path(digest).unlink(missing_ok=True)
