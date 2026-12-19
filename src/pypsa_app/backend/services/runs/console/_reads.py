"""Tiered console reads, the local file, the archived blob, then stitched segments."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Run
from pypsa_app.backend.services.runs.console import _files, _segments
from pypsa_app.backend.workdir.paths import content_store

if TYPE_CHECKING:
    import uuid
    from pathlib import Path

logger = logging.getLogger(__name__)


def _local_log(run_id: uuid.UUID) -> Path | None:
    """Return the run's local log, None when it regrew with shifted offsets."""
    return None if _files.was_regrown(run_id) else _files.log_path(run_id)


def _blob_path(run_id: uuid.UUID, *, strict: bool = False) -> Path | None:
    """Return the content store's cached copy of the run's log, None without one.

    A failed fetch logs a warning and counts as none, or raises when ``strict``.
    """
    with new_session() as db:
        run = db.get(Run, run_id)
        digest = None if run is None else run.log_hash
    if digest is None:
        return None
    try:
        return content_store().local_path(digest)
    except Exception:
        if strict:
            raise
        logger.warning(
            "Run %s: reading its console log from the bucket failed",
            run_id,
            exc_info=True,
        )
        return None


class Reader:
    """Read one run's console by offset, resolving its archived blob once.

    Once bytes have been read, a blob that can no longer be fetched raises instead
    of reading as the end of the log.
    """

    def __init__(self, run_id: uuid.UUID) -> None:
        self._run_id = run_id
        self._blob: Path | None = None
        self._from_blob = False

    def read(self, offset: int, limit: int) -> bytes:
        """Up to ``limit`` bytes from ``offset``.

        Reads the local file unless it regrew, else the blob, else the stitched
        segments.
        """
        local = _local_log(self._run_id)
        data = None if local is None else _files.read_at(local, offset, limit)
        if data is not None:
            return data
        if self._blob is None:
            self._blob = _blob_path(self._run_id, strict=self._from_blob)
        if self._blob is None and not self._from_blob:
            return _segments.read(self._run_id, offset, limit) or b""
        data = self._read_blob(offset, limit)
        if data is None and self._from_blob:
            # The cache evicted the blob mid-stream: fetch it again or fail.
            self._blob = _blob_path(self._run_id, strict=True)
            data = self._read_blob(offset, limit)
            if data is None:
                msg = f"run {self._run_id}: its console log vanished mid-read"
                raise FileNotFoundError(msg)
        if data is None:
            self._blob = None
            return b""
        self._from_blob = True
        return data

    def _read_blob(self, offset: int, limit: int) -> bytes | None:
        return None if self._blob is None else _files.read_at(self._blob, offset, limit)


def read(run_id: uuid.UUID, offset: int, limit: int) -> bytes:
    """Up to ``limit`` bytes of the console from ``offset``.

    Reads the local file while it exists, else the archived blob, else the stitched
    segments, else nothing.
    """
    return Reader(run_id).read(offset, limit)


def tail(run_id: uuid.UUID, max_bytes: int) -> str:
    """Return the last ``max_bytes`` of the console, decoded leniently.

    Empty when there is no console.
    """
    local = _local_log(run_id)
    text = None if local is None else _files.tail_of(local, max_bytes)
    if text is not None:
        return text
    blob = _blob_path(run_id)
    if blob is None:
        return _segments.tail(run_id, max_bytes) or ""
    return _files.tail_of(blob, max_bytes) or ""
