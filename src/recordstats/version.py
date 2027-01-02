"""The content identity of a stored record."""

from __future__ import annotations

import hashlib
import os
import stat
from typing import TYPE_CHECKING

from recordstats.confine import allowed_target

if TYPE_CHECKING:
    from pathlib import Path

_CHUNK = 1 << 20


def manifest_digest(record_dir: Path) -> str:
    """Return the sha256 of the record's manifest, which every rewrite changes.

    A link into the store is followed. One that leads out of the record and the link
    roots is a `CorruptRecordError`, anything but a regular file an `OSError`.
    """
    source = record_dir.resolve()
    target, _ = allowed_target(source / "manifest.json", source)
    # Non-blocking, so opening a FIFO never waits for a writer.
    fd = os.open(target, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            msg = "the record's manifest is not a regular file"
            raise OSError(msg)
        digest = hashlib.sha256()
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()
