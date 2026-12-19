"""The local tier of a run's console: ``stdout.log`` under ``settings.runs_path``.

The only module that reads ``settings.runs_path`` (``tests/structure/test_layering.py``
pins it). The run job appends the compute backend's console tail to the file.
"""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING

from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    import uuid
    from pathlib import Path

_CONSOLE_LOG_NAME = "stdout.log"


def run_dir(run_id: uuid.UUID) -> Path:
    """Return the directory holding one run's app-side storage."""
    return settings.runs_path / str(run_id)


def log_path(run_id: uuid.UUID) -> Path:
    """Return the run's console log file, whether or not it exists yet."""
    return run_dir(run_id) / _CONSOLE_LOG_NAME


def append(run_id: uuid.UUID, text: str) -> int:
    """Append ``text`` to the run's console log.

    Creates the directory on first write and returns the file's new size in bytes.
    """
    path = log_path(run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("ab") as f:
        f.write(text.encode())
        return f.tell()


def size(run_id: uuid.UUID) -> int:
    """Return the local log's current size in bytes, 0 when it does not exist."""
    try:
        return log_path(run_id).stat().st_size
    except (FileNotFoundError, NotADirectoryError):
        return 0


def read_at(path: Path, offset: int, limit: int) -> bytes | None:
    """Up to ``limit`` bytes of ``path`` from ``offset``, None when it is absent.

    Empty past the end of the file.
    """
    try:
        with path.open("rb") as f:
            f.seek(offset)
            return f.read(limit)
    except FileNotFoundError:
        return None


def tail_of(path: Path, max_bytes: int) -> str | None:
    """Return the last ``max_bytes`` of ``path`` decoded leniently, None when absent.

    A window starting mid-line drops its leading partial line, unless that would
    drop everything.
    """
    try:
        with path.open("rb") as f:
            end = f.seek(0, 2)
            start = max(0, end - max_bytes)
            f.seek(start)
            data = f.read()
    except FileNotFoundError:
        return None
    text = data.decode("utf-8", errors="replace")
    if start == 0:
        return text
    _, newline, after = text.partition("\n")
    return after if newline else text


def reset(run_id: uuid.UUID) -> None:
    """Unlink the local console log. A no-op when it is absent."""
    log_path(run_id).unlink(missing_ok=True)


def delete(run_id: uuid.UUID) -> None:
    """Remove a run's whole storage directory. A no-op when it is absent."""
    shutil.rmtree(run_dir(run_id), ignore_errors=True)
