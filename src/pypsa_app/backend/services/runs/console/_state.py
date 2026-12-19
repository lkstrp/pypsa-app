"""The run's ``log_state`` column, as the console writes and reads it."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.database import begin_write, new_session
from pypsa_app.backend.models import Run, RunLogState
from pypsa_app.backend.services.runs.console import _files

if TYPE_CHECKING:
    import uuid

_WRITABLE = frozenset({None, RunLogState.LIVE})


def append(
    run_id: uuid.UUID,
    text: str,
    *,
    offset: int = 0,
    cursor: int | None = None,
    complete: bool = False,
) -> int:
    """Append ``text``, read from backend ``offset``, and return the file's new size.

    ``cursor`` is the backend offset the log reaches after ``text``, ``complete``
    that ``text`` ends the backend's output.

    Writes only while ``log_state`` is NULL or ``live``, under the run row's lock:
    once the archive marks the log ``archiving`` it is the only writer, and a late
    monitor drain is dropped. The first byte sets ``log_state`` to ``live``. A file
    created at a non-zero offset holds shifted bytes, so it is marked regrown. One
    recreated from offset 0, as an adopting worker drains it, is not.
    """
    with new_session() as db:
        begin_write(db)
        run = db.scalar(select(Run).where(Run.id == run_id).with_for_update())
        if run is not None and run.log_state not in _WRITABLE:
            db.rollback()
            return _files.size(run_id)
        # Marked before the bytes, so a crash between the two cannot leave shifted
        # bytes unmarked.
        shifted = bool(text) and offset > 0 and _files.size(run_id) == 0
        if shifted:
            _files.mark_regrown(run_id)
        try:
            new_size = _files.append(run_id, text, cursor=cursor, complete=complete)
        except BaseException:
            if shifted and _files.size(run_id) == 0:
                _files.clear_regrown(run_id)
            raise
        if run is not None and text and run.log_state is None:
            run.log_state = RunLogState.LIVE
        db.commit()
    return new_size


def state(run_id: uuid.UUID) -> RunLogState | None:
    """Return the run's ``log_state``, None before its first byte or when unknown."""
    with new_session() as db:
        return db.scalar(select(Run.log_state).where(Run.id == run_id))
