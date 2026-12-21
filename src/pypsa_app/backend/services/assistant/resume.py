"""Deliver settled monitors into their session: the ``delivery`` job and the fold.

``services/assistant/monitors.py`` decides when a watched run or workflow clone fires,
expires, clears or wakes early and enqueues one ``delivery`` job per session with a
pending wake. ``deliver`` is that job's body: one ``event`` message carrying the
note of every pending wake, a fresh ``queued`` assistant row and its ``turn`` job.
``monitor_context`` is the fold a turn the user opens first calls, carrying the same
notes in its own prompt. Both stamp first and note only the rows their stamp won, so
each wake is noted once, and report each of them through its monitor's watch branch.

The monitor columns the delivery stamps (``delivered_message_id`` and
``early_delivered_message_id``) are written here and in ``monitors.py`` only.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import and_, delete, or_, select, update

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.agent import MonitorOutcomeStatus

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import ConflictError, DomainError
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import (
    AgentMessage,
    AgentMonitor,
    AgentSession,
    MonitorKind,
    MonitorState,
    ProjectRole,
    User,
)
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.access.resolve import (
    load_project_for_access,
    resolve_access,
)
from pypsa_app.backend.services.assistant import watch
from pypsa_app.backend.services.assistant.graph import current_step
from pypsa_app.backend.services.assistant.monitors import pending_wakes
from pypsa_app.backend.services.assistant.outcomes import (
    clone_failure,
    early_wake_text,
    outcome_text,
)
from pypsa_app.backend.services.assistant.turn_open import open_spec

logger = logging.getLogger(__name__)


def _ref_status(monitor: AgentMonitor, *, failed: bool) -> MonitorOutcomeStatus:
    if monitor.state == MonitorState.EXPIRED:
        return "timed_out"
    if monitor.state == MonitorState.CLEARED:
        return "cancelled"
    return "failed" if failed else "finished"


def _ref_part(monitor: AgentMonitor) -> dict[str, Any]:
    """One ref part for a settled monitor, dispatched on its kind.

    A run monitor keeps its unchanged ``run-ref`` shape since the client
    resolves the run itself. A clone monitor carries its outcome so a
    chip can render in every settled state.
    """
    if monitor.kind == MonitorKind.RUN:
        return {
            "type": "run-ref",
            "run_id": str(monitor.subject_id),
            "name": monitor.name,
        }
    outcome = cast("dict[str, Any]", monitor.outcome or {})
    started_at = monitor.created_at.isoformat()
    finished_at = monitor.settled_at.isoformat() if monitor.settled_at else None
    failed, error = clone_failure(outcome)
    return {
        "type": "clone-ref",
        "project_id": str(monitor.subject_id),
        "name": monitor.name,
        "status": _ref_status(monitor, failed=failed),
        "error": error,
        "started_at": started_at,
        "finished_at": finished_at,
    }


def _pointer(monitor: AgentMonitor, *, early: bool) -> str:
    """Return the pointer line a note degrades to when its rendering raises."""
    # The stamp drops a correction from the pending set, so the pointer
    # carries its notice.
    corrected = (
        "; its verdict changed since its last wake, it replaces the earlier one"
        if not early and (monitor.outcome or {}).get("corrected")
        else ""
    )
    return (
        f"Monitor {monitor.id} on {monitor.kind} {monitor.name} "
        f"({monitor.subject_id}) settled{corrected}; "
        "call get_run_status or monitor for details."
    )


def _note(db: Session, monitor: AgentMonitor, *, early: bool) -> str:
    """One monitor's note, degraded to a pointer line when its rendering raises."""
    try:
        return early_wake_text(db, monitor) if early else outcome_text(db, monitor)
    except Exception:
        logger.warning(
            "Monitor note could not render",
            extra={"monitor_id": str(monitor.id)},
            exc_info=True,
        )
        return _pointer(monitor, early=early)


# Rows per guarded settled-stamp UPDATE: one OR term each, kept well under
# SQLite's expression depth limit of 1000.
_STAMP_CHUNK = 200


def _stamp(
    db: Session,
    monitors: list[AgentMonitor],
    message_id: uuid.UUID,
    *,
    early: bool,
) -> list[uuid.UUID]:
    """Stamp ``message_id`` on each of ``monitors`` still unstamped.

    Returns the ids this call stamped. The caller commits.

    A settled row is stamped only while its ``settled_at`` is the one read, so a row
    re-armed or fired again since then is left for the delivery of its new wake.
    Settled rows go in chunks of ``_STAMP_CHUNK`` within the caller's transaction.
    """
    if not monitors:
        return []
    if early:
        return list(
            db.scalars(
                update(AgentMonitor)
                .where(
                    AgentMonitor.id.in_([m.id for m in monitors]),
                    AgentMonitor.early_delivered_message_id.is_(None),
                )
                .values(early_delivered_message_id=message_id)
                .returning(AgentMonitor.id)
                .execution_options(synchronize_session=False)
            )
        )
    won: list[uuid.UUID] = []
    for start in range(0, len(monitors), _STAMP_CHUNK):
        match = or_(
            *(
                and_(
                    AgentMonitor.id == m.id,
                    AgentMonitor.settled_at.is_(None)
                    if m.settled_at is None
                    else AgentMonitor.settled_at == m.settled_at,
                )
                for m in monitors[start : start + _STAMP_CHUNK]
            )
        )
        won += db.scalars(
            update(AgentMonitor)
            .where(match, AgentMonitor.delivered_message_id.is_(None))
            .values(delivered_message_id=message_id)
            .returning(AgentMonitor.id)
            .execution_options(synchronize_session=False)
        )
    return won


def _stamp_and_note(
    db: Session,
    settled: list[AgentMonitor],
    early: list[AgentMonitor],
    message_id: uuid.UUID,
) -> tuple[list[AgentMonitor], list[str]]:
    """Stamp ``message_id`` on ``settled`` and ``early`` through the guarded update.

    Only the rows this call won are noted, so a row another writer stamped first is
    never noted twice. Each won row, but a cleared one, is then reported through its
    watch branch (``watch.report_wake``) in the caller's transaction.

    A won row keeps the ``settled_at`` it was evaluated at, even when its note
    renders a verdict rewritten since: the next sweep re-arms it, so evaluation
    applies the verify-record wait and the replacement notice to that verdict.

    Returns the won settled monitors in input order and their notes, settled notes
    first, then early ones.
    """
    won = set(_stamp(db, settled, message_id, early=False))
    won_early = set(_stamp(db, early, message_id, early=True))
    won_settled = [m for m in settled if m.id in won]
    early_won = [m for m in early if m.id in won_early]
    notes = [_note(db, m, early=False) for m in won_settled]
    notes += [_note(db, m, early=True) for m in early_won]
    # Early first, so a monitor that also settled reports through the re-armed branch.
    early_notes = notes[len(won_settled) :]
    for monitor, note in zip(early_won, early_notes, strict=True):
        watch.report_wake(db, monitor.session_id, monitor, "early", note)
    for monitor, note in zip(won_settled, notes, strict=False):
        if monitor.state != MonitorState.CLEARED:
            wake = "fired" if monitor.state == MonitorState.FIRED else "expired"
            watch.report_wake(db, monitor.session_id, monitor, wake, note)
    return won_settled, notes


@dataclass(frozen=True)
class Delivery:
    """What ``deliver`` wrote: the event and reply ids, and whether monitors went."""

    ids: list[uuid.UUID]
    monitors_dropped: bool = False


def deliver(session_id: uuid.UUID) -> Delivery:
    """Carry ``session_id``'s pending wakes into it as one event message.

    Its ``delivery`` job is closed too.

    The event notes only the wakes this call stamped; a wake another writer stamped
    after the read is left out. A gone session, nothing pending, an open row already
    in the session, or no wake won only closes the job and returns no ids: the
    queued turn's fold carries the notes. An owner no longer at least an editor of
    the project has the session's monitors dropped and gets no ids, with
    ``monitors_dropped`` set. Any other failure propagates (leaving the session
    rolls back), so the lapsed lease retries.
    Returns the event row's id and the queued reply's id once delivered.
    """
    with new_session() as db:

        def close(*, monitors_dropped: bool = False) -> Delivery:
            queue.mark_done(db, "delivery", session_id)
            db.commit()
            return Delivery([], monitors_dropped)

        session = db.get(AgentSession, session_id)
        wakes = pending_wakes(db, session_id)
        if session is None or not (wakes.settled or wakes.early):
            return close()
        # The owner may have lost edit access since arming: their watches go with it,
        # so no run output reaches a conversation they can still read.
        try:
            require(
                resolve_access(
                    db.get(User, session.user_id),
                    load_project_for_access(db, session.project_id),
                    not_found="Project not found",
                    action="monitor_delivery",
                    write=True,
                ),
                ProjectRole.EDITOR,
            )
        except DomainError:
            branch_ids = db.scalars(
                select(AgentMonitor.branch_id).where(
                    AgentMonitor.session_id == session.id
                )
            ).all()
            db.execute(
                delete(AgentMonitor).where(AgentMonitor.session_id == session.id)
            )
            # In the delete's own transaction, so no open watch outlives its row.
            watch.cancel_watches(db, session.id, branch_ids)
            return close(monitors_dropped=True)

        # An "event" turn, a system-styled chat row the model still reads as user.
        # Its parts are filled once the stamp says which wakes it carries.
        event_row = AgentMessage(
            session_id=session.id,
            step_id=current_step(db, session.id),
            role="event",
            parts={"version": 1, "parts": []},
        )
        reply_id = uuid.uuid4()
        try:
            open_spec(db, session, event_row, message_id=reply_id)
        except ConflictError:
            db.rollback()
            return close()
        # Lock order: message insert, monitor rows, then the session row (report_wake).
        won_settled, notes = _stamp_and_note(
            db, wakes.settled, wakes.early, event_row.id
        )
        if not notes:
            db.rollback()
            return close()
        parts: list[dict[str, Any]] = [{"type": "text", "text": "\n\n".join(notes)}]
        parts += [_ref_part(monitor) for monitor in won_settled]
        event_row.parts = {"version": 1, "parts": parts}
        queue.mark_done(db, "delivery", session_id)
        db.commit()
        return Delivery([event_row.id, reply_id])


def monitor_context(
    db: Session, session: AgentSession, *, delivered_message_id: uuid.UUID
) -> dict[str, Any]:
    """Return the turn-opening ``MonitorContext`` shape for ``session``.

    It holds every still armed row plus one note per wake no event message has
    carried yet.

    The pending wakes and the session's cleared undelivered rows are stamped with
    ``delivered_message_id``, the turn's own prompt row, through guarded updates, so
    a row a delivery stamped in the same window is skipped rather than noted twice.
    Runs no subprocess and does not commit, the opening turn's commit covers the
    stamps.
    """
    armed_rows = db.scalars(
        select(AgentMonitor)
        .where(
            AgentMonitor.session_id == session.id,
            AgentMonitor.state == MonitorState.ARMED,
        )
        .order_by(AgentMonitor.created_at)
    ).all()
    armed = [
        {
            "id": str(monitor.id),
            "kind": str(monitor.kind),
            "subject_id": str(monitor.subject_id),
            "name": monitor.name,
            "started_at": monitor.created_at.isoformat(),
            "deadline": (
                monitor.deadline.isoformat() if monitor.deadline is not None else None
            ),
        }
        for monitor in armed_rows
    ]

    wakes = pending_wakes(db, session.id)
    cleared = db.scalars(
        select(AgentMonitor).where(
            AgentMonitor.session_id == session.id,
            AgentMonitor.state == MonitorState.CLEARED,
            AgentMonitor.delivered_message_id.is_(None),
        )
    ).all()
    settled = sorted([*wakes.settled, *cleared], key=lambda m: m.created_at)
    _, notes = _stamp_and_note(db, settled, wakes.early, delivered_message_id)
    return {"armed": armed, "notes": notes}


__all__ = ["deliver", "monitor_context"]
