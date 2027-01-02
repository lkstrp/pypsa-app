"""The shared content store bucket, one client per process."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend import settings
from pypsa_app.backend.process_state import Holder

if TYPE_CHECKING:
    from pypsa_app.backend.bucket.client import Bucket


def _build() -> Bucket | None:
    current = settings.current()
    if not current.store_bucket_enabled:
        return None
    # Loads the S3 packages, which only a configured bucket needs.
    from pypsa_app.backend.bucket.client import Bucket  # noqa: PLC0415

    return Bucket.from_settings(current)


holder: Holder[Bucket | None] = Holder(_build)


def bucket() -> Bucket | None:
    """Return the process-wide bucket client, None when no bucket is configured."""
    return holder.current()


def require_bucket() -> Bucket:
    """Return the process-wide bucket client, asserting a bucket is configured."""
    b = bucket()
    assert b is not None, "a bucket is configured"  # noqa: S101
    return b


__all__ = ["bucket", "holder", "require_bucket"]
