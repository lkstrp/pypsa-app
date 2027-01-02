"""The memoized content hash of a hub file."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from pypsa_app.backend.cache import get_cache_service
from pypsa_app.backend.workdir.tree import tier_blob_digest
from pypsa_app.backend.workdir.verified import open_verified
from runner.contentstore import is_digest, stream_digest

if TYPE_CHECKING:
    from os import stat_result
    from pathlib import Path

__all__ = ["Stamp", "content_digest", "file_stamp"]

_MEMO_TTL = 7 * 24 * 3600

Stamp = tuple[str, int, int, int, int]


def content_digest(local: Path) -> tuple[Stamp | None, str]:
    """Return the stamp and sha256 of hub file `local`, whose folders are resolved.

    A link swapped in since, or anything but a regular file, is a `FileChangedError`.
    A tier blob is named by its digest, so a lazy link hashes without a fetch. A
    run may name any other file like one, so its bytes are read.
    """
    if digest := tier_blob_digest(local):
        return None, digest
    with open_verified(local) as handle:
        # Stat before reading, so a write during the read leaves the stamp stale.
        stamp = _of(local, os.fstat(handle.fileno()))
        key = "filehash:" + ":".join(map(str, stamp))
        memo = get_cache_service()
        hit = memo.get(key)
        if isinstance(hit, str) and is_digest(hit):
            return stamp, hit
        digest = stream_digest(handle)
    memo.set(key, digest, ttl=_MEMO_TTL)
    return stamp, digest


def _of(local: Path, stat: stat_result) -> Stamp:
    """Stamp with inode and ctime, which catch a replacement keeping size and mtime."""
    return (str(local), stat.st_size, stat.st_mtime_ns, stat.st_ino, stat.st_ctime_ns)


def file_stamp(local: Path) -> Stamp:
    """Return what `content_digest` memoizes the file at `local` by, as it is now."""
    with open_verified(local) as handle:
        return _of(local, os.fstat(handle.fileno()))
