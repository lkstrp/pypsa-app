"""The shared content store bucket, one client per process."""

from __future__ import annotations

from pypsa_app.backend import settings
from pypsa_app.backend.bucket.client import Bucket
from pypsa_app.backend.process_state import Holder

client: Holder[Bucket | None] = Holder(lambda: Bucket.from_settings(settings.current()))


def bucket() -> Bucket | None:
    """Return the process-wide bucket client, None when no bucket is configured."""
    return client.current()


def require_bucket() -> Bucket:
    """Return the process-wide bucket client, asserting a bucket is configured."""
    b = bucket()
    assert b is not None, "a bucket is configured"  # noqa: S101
    return b


__all__ = ["Bucket", "bucket", "client", "require_bucket"]
