"""Streaming sha256 check shared by every reader of bucket bytes."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

from pypsa_app.backend.errors import BlobCorruptError

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator


def verify_stream(
    pieces: Iterable[bytes],
    *,
    expect_hash: str,
    digest: str,
    expect_size: int | None = None,
    key: str | None = None,
    hold_last: bool = False,
) -> Iterator[bytes]:
    """Yield `pieces`, then check their sha256 (and size, if given).

    Raises `BlobCorruptError` for `digest` (carrying `key`, the bucket key proven
    bad) on a mismatch. With `hold_last` the final piece is withheld until the
    check passes, so a consumer never receives a complete wrong stream.
    """
    hasher = hashlib.sha256()
    size = 0
    pending: bytes | None = None
    for piece in pieces:
        hasher.update(piece)
        size += len(piece)
        if hold_last:
            if pending is not None:
                yield pending
            pending = piece
        else:
            yield piece
    got = hasher.hexdigest()
    if got != expect_hash or (expect_size is not None and size != expect_size):
        msg = f"Stored bytes of blob {digest} do not match {expect_hash}"
        raise BlobCorruptError(msg, digest, key=key)
    if pending is not None:
        yield pending


def sha256_of(pieces: Iterable[bytes]) -> str:
    """The sha256 hex digest of `pieces`, consumed to the end."""
    hasher = hashlib.sha256()
    for piece in pieces:
        hasher.update(piece)
    return hasher.hexdigest()
