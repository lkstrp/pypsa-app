"""The durable blob tier a commit checks and writes its index into."""

from typing import Protocol

from pypsa_app.backend.bucket import require_bucket
from pypsa_app.backend.bucket.types import ChunkList


class BlobTier(Protocol):
    def head(self, digest: str) -> int | None: ...

    def head_blob(self, digest: str) -> int | None: ...

    def chunk_list(self, digest: str) -> ChunkList | None: ...

    def put_bytes(self, key: str, data: bytes) -> None: ...


def durable_tier() -> BlobTier:
    """Return the bucket, without which there are no snapshots."""
    return require_bucket()
