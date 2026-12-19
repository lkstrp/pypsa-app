"""The local tier of a run's console: ``stdout.log`` under ``settings.runs_path``.

The only module that reads ``settings.runs_path`` (``tests/structure/test_layering.py``
pins it). The run job appends the compute backend's console tail to the file.
"""

from __future__ import annotations

import contextlib
import os
import shutil
from typing import TYPE_CHECKING

from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    import uuid
    from pathlib import Path

_CONSOLE_LOG_NAME = "stdout.log"
_REGROWN_MARKER = "stdout.log.regrown"
# Present once a drain read the exited job's last chunk: the local log is whole.
_COMPLETE_NAME = "stdout.complete"
# "<offset> <size>": the backend offset the local log reaches and the log's size
# there. The two differ once the backend replaced invalid UTF-8, which re-encodes
# to more bytes.
_CURSOR_NAME = "stdout.offset"


def run_dir(run_id: uuid.UUID) -> Path:
    """Return the directory holding one run's app-side storage."""
    return settings.runs_path / str(run_id)


def log_path(run_id: uuid.UUID) -> Path:
    """Return the run's console log file, whether or not it exists yet."""
    return run_dir(run_id) / _CONSOLE_LOG_NAME


def append(
    run_id: uuid.UUID, text: str, *, cursor: int | None = None, complete: bool = False
) -> int:
    """Append ``text`` to the run's console log.

    Creates the directory on first write and returns the file's new size in bytes.
    With ``cursor``, also records the backend offset the log now reaches. With
    ``complete``, ``text`` ends the backend's output, recorded last of all.
    """
    path = log_path(run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    if cursor is not None and not (run_dir(run_id) / _CURSOR_NAME).exists():
        # Before the first bytes too, so a crash after them cannot skip output. A
        # log written without a marker so far starts from its file size.
        start = size(run_id)
        _write_marker(run_id, start, start)
    with path.open("ab") as f:
        f.write(text.encode())
        new_size = f.tell()
    if cursor is not None:
        # After the bytes: a crash between the two leaves bytes past the recorded
        # size, which `resume` truncates before re-reading them.
        _write_marker(run_id, cursor, new_size)
    if complete:
        (run_dir(run_id) / _COMPLETE_NAME).touch()
    return new_size


def resume(run_id: uuid.UUID) -> int:
    """Return the backend offset to resume the drain at.

    Truncates the log to the size recorded with the offset first, dropping bytes a
    crash left past it. A log written without a marker resumes at its file size.
    """
    current = size(run_id)
    with contextlib.suppress(FileNotFoundError, NotADirectoryError, ValueError):
        offset, _, recorded = (
            (run_dir(run_id) / _CURSOR_NAME).read_text().partition(" ")
        )
        if recorded and current > int(recorded):
            os.truncate(log_path(run_id), int(recorded))
        return int(offset)
    return current


def cursor(run_id: uuid.UUID) -> tuple[int, int] | None:
    """Return the recorded ``(backend offset, log size)`` pair, None without one."""
    with contextlib.suppress(FileNotFoundError, NotADirectoryError, ValueError):
        offset, _, recorded = (
            (run_dir(run_id) / _CURSOR_NAME).read_text().partition(" ")
        )
        return int(offset), int(recorded)
    return None


def set_cursor(run_id: uuid.UUID, offset: int, size: int) -> None:
    """Record that the local log's first ``size`` bytes reach backend ``offset``."""
    _write_marker(run_id, offset, size)


def _write_marker(run_id: uuid.UUID, offset: int, size: int) -> None:
    marker = run_dir(run_id) / _CURSOR_NAME
    tmp = marker.with_suffix(".tmp")
    tmp.write_text(f"{offset} {size}")
    tmp.replace(marker)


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


def tail_text(data: bytes, start: int) -> str:
    """Decode ``data``, the console's bytes from offset ``start``, leniently.

    A window starting mid-line drops its leading partial line, unless that would
    drop everything.
    """
    text = data.decode("utf-8", errors="replace")
    if start == 0:
        return text
    _, newline, after = text.partition("\n")
    return after if newline else text


def tail_of(path: Path, max_bytes: int) -> str | None:
    """Return the last ``max_bytes`` of ``path`` decoded leniently, None when absent."""
    try:
        with path.open("rb") as f:
            end = f.seek(0, 2)
            start = max(0, end - max_bytes)
            f.seek(start)
            data = f.read()
    except FileNotFoundError:
        return None
    return tail_text(data, start)


def is_complete(run_id: uuid.UUID) -> bool:
    """Whether a drain read the end of the backend's output into the local log."""
    return (run_dir(run_id) / _COMPLETE_NAME).exists()


def reset(run_id: uuid.UUID) -> None:
    """Unlink the local console log and its markers. A no-op when absent."""
    log_path(run_id).unlink(missing_ok=True)
    for name in (_REGROWN_MARKER, _CURSOR_NAME, _COMPLETE_NAME):
        (run_dir(run_id) / name).unlink(missing_ok=True)


def mark_regrown(run_id: uuid.UUID) -> None:
    """Record that the local log was recreated mid-run and holds shifted bytes."""
    run_dir(run_id).mkdir(parents=True, exist_ok=True)
    (run_dir(run_id) / _REGROWN_MARKER).touch()


def clear_regrown(run_id: uuid.UUID) -> None:
    """Drop the regrown mark, a no-op when absent."""
    (run_dir(run_id) / _REGROWN_MARKER).unlink(missing_ok=True)


def adopt_regrown(run_id: uuid.UUID) -> None:
    """Keep a regrown log as a partial one: drop its regrown and complete marks."""
    for name in (_REGROWN_MARKER, _COMPLETE_NAME):
        (run_dir(run_id) / name).unlink(missing_ok=True)


def was_regrown(run_id: uuid.UUID) -> bool:
    """Whether the local log was recreated after segments were cut."""
    return (run_dir(run_id) / _REGROWN_MARKER).exists()


def delete(run_id: uuid.UUID) -> None:
    """Remove a run's whole storage directory. A no-op when it is absent."""
    shutil.rmtree(run_dir(run_id), ignore_errors=True)
