"""The durable blob tier a commit checks its blobs against."""

from typing import Protocol

from pypsa_app.backend.bucket import require_bucket


class BlobTier(Protocol):
    def head_blob(self, digest: str) -> int | None: ...


def durable_tier() -> BlobTier:
    """Return the bucket, without which there are no snapshots."""
    return require_bucket()
