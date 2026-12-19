"""The run's ``log_state`` column, as the console writes and reads it."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select, update

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Run, RunLogState
from pypsa_app.backend.services.runs.console import _files

if TYPE_CHECKING:
    import uuid


def append(
    run_id: uuid.UUID, text: str, *, cursor: int | None = None, complete: bool = False
) -> int:
    """Append ``text`` to the run's console log and return the file's new size.

    ``cursor`` is the backend offset the log reaches after ``text``, ``complete``
    that ``text`` ends the backend's output.

    The first byte sets ``log_state`` to ``live``. The guard on NULL keeps a drain
    that runs under ``archiving`` from flipping the state back.
    """
    new_size = _files.append(run_id, text, cursor=cursor, complete=complete)
    if text and new_size == len(text.encode()):
        with new_session() as db:
            db.execute(
                update(Run)
                .where(Run.id == run_id, Run.log_state.is_(None))
                .values(log_state=RunLogState.LIVE)
            )
            db.commit()
    return new_size


def state(run_id: uuid.UUID) -> RunLogState | None:
    """Return the run's ``log_state``, None before its first byte or when unknown."""
    with new_session() as db:
        return db.scalar(select(Run.log_state).where(Run.id == run_id))
