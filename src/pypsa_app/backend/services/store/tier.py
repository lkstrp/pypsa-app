"""The durable blob tier a commit checks and writes its index into."""

import uuid
from pathlib import Path
from typing import Protocol

from pypsa_app.backend.bucket import bucket
from pypsa_app.backend.workdir.paths import local_store
from runner.contentstore import DirectoryStore


class BlobTier(Protocol):
    def head_blob(self, digest: str) -> int | None: ...

    def put_bytes(self, key: str, data: bytes) -> None: ...


class DiskTier:
    """The hub's disk tier: objects by digest, index objects under the same root."""

    def __init__(self, store: DirectoryStore) -> None:
        self._store = store

    def head_blob(self, digest: str) -> int | None:
        return self._store.size(digest)

    def put_bytes(self, key: str, data: bytes) -> None:
        dest = self._store.root / key
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = Path(f"{dest}.{uuid.uuid4().hex}.tmp")
        try:
            tmp.write_bytes(data)
            tmp.replace(dest)
        finally:
            if tmp.exists():
                tmp.unlink()


def durable_tier() -> BlobTier:
    """Return the bucket when one is configured, else the hub's disk tier."""
    b = bucket()
    return b if b is not None else DiskTier(local_store())
