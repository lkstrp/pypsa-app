"""Undo the last turn, deleting what it created and restoring what it edited."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.errors import ConflictError, ErrorCode, NotFoundError
from pypsa_app.backend.models import (
    OPEN_STATUSES,
    AgentMessage,
    AgentSession,
    ProjectRole,
    Report,
    Run,
    utcnow,
)
from pypsa_app.backend.schemas.agent import (
    AgentMessageParts,
    CardUndone,
    ChangeCardPart,
    TurnUndoResponse,
)
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.assistant.turn_changes import TurnChanges
from pypsa_app.backend.services.assistant.versions import last_reply
from pypsa_app.backend.services.projects.publish import request_publish
from pypsa_app.backend.services.reports.document import (
    delete_report,
    lock_and_refresh,
)
from pypsa_app.backend.services.runs.control import cancel_run
from pypsa_app.backend.services.runs.live import require_workdir_writable
from pypsa_app.backend.services.runs.status import TERMINAL_STATUSES
from pypsa_app.backend.workdir.git import restore_paths
from pypsa_app.backend.workdir.paths import has_workflow

if TYPE_CHECKING:
    import uuid
    from datetime import datetime

    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.access.policy import Access


class TurnRunningError(ConflictError):
    """The turn is still open, so it can be undone once it settles."""

    code = ErrorCode.TURN_RUNNING


def undo_turn(
    db: Session, access: Access, session_id: uuid.UUID, message_id: uuid.UUID
) -> TurnUndoResponse:
    """Undo the session's last reply, once, and record it on the row and its card.

    Raises ``ConflictError`` for a reply that is not the last one, is still open,
    has no record, or was already undone, and when files must be restored while a
    run is live on the project (the turn's runs are cancelled first, so the user can
    undo again once they stop). Nothing but that cancel is changed on a refusal.
    """
    require(access, ProjectRole.EDITOR)
    session = db.get(AgentSession, session_id)
    row = db.get(AgentMessage, message_id, with_for_update=True)
    if session is None or row is None or row.session_id != session_id:
        msg = "Message not found"
        raise NotFoundError(msg)
    reply = last_reply(session)
    if reply is None or reply.id != row.id:
        msg = "Only the last reply can be undone"
        raise ConflictError(msg)
    if row.status in OPEN_STATUSES:
        msg = "The turn is still running"
        raise TurnRunningError(msg)
    record = row.turn_changes
    if not record:
        msg = "This turn recorded no changes"
        raise ConflictError(msg)
    _refuse_undone(record)

    changes = TurnChanges.from_record(record)
    envelope = AgentMessageParts.model_validate(row.parts)
    card = next((p for p in envelope.parts if isinstance(p, ChangeCardPart)), None)
    undone = CardUndone(study_steps=list(changes.study_steps))

    project = session.project
    restores_files = (
        card is not None
        and card.restorable
        and bool(card.from_tree)
        and bool(card.to_tree)
        and project is not None
        and has_workflow(project)
    )
    # The cancel commits, so it stands when the guard refuses and a retry can pass.
    _undo_runs(db, access, row, changes, undone)
    if restores_files:
        require_workdir_writable(db, project)
    # The cancel's commit dropped the row lock, and a concurrent undo may have
    # passed meanwhile: lock again and claim the undo before the reports commit.
    # The files go first, so a failed restore leaves the turn undoable as it was.
    db.refresh(row, with_for_update=True)
    record = row.turn_changes or {}
    _refuse_undone(record)
    if restores_files:
        restored = restore_paths(project, card.from_tree, card.to_tree)
        undone.restored_files = restored.restored
        undone.kept_files = restored.kept
        # The next turn diffs from the newest snapshot, which is the base again.
        row.tree_sha = card.from_tree
        request_publish(db, project.id, cause="write", message_id=row.id)
    elif card is not None and card.to_tree is None:
        # A card settled from a live one (a reaped turn) never diffed the
        # files, so the paths the turn's tool calls changed stand for them.
        undone.kept_files = sorted(changes.paths)
    elif card is not None:
        undone.kept_files = [f.path for f in card.files]
    row.turn_changes = {**record, "undone": undone.model_dump(mode="json")}
    db.commit()
    _undo_reports(db, access, changes, row.completed_at, undone)

    if card is not None:
        card.undone = undone
    row.parts = envelope.model_dump(mode="json")
    row.turn_changes = {**record, "undone": undone.model_dump(mode="json")}
    session.updated_at = utcnow()
    db.commit()
    return TurnUndoResponse(undone=undone)


# The runs an undo attempt stopped, kept across a refused attempt.
_STOPPED_KEY = "undo_stopped_runs"


def _refuse_undone(record: dict) -> None:
    if record.get("undone") is not None:
        msg = "This turn was already undone"
        raise ConflictError(msg)


def _undo_reports(
    db: Session,
    access: Access,
    changes: TurnChanges,
    settled_at: datetime | None,
    undone: CardUndone,
) -> None:
    """Delete the created reports and restore the edited ones, skipping the gone.

    A report saved after the turn settled, or whose text is no longer what the
    turn last wrote, is kept as it is, so undo never overwrites the user's text,
    mid-turn saves included.
    """

    def saved_since(report: Report) -> bool:
        written = changes.reports_written.get(report.id)
        after_settle = settled_at is not None and report.updated_at > settled_at
        if not after_settle and (written is None or report.markdown == written):
            return False
        undone.kept_reports.append(report.id)
        return True

    for report_id in changes.reports_created:
        report = db.get(Report, report_id)
        if report is not None and not saved_since(report):
            delete_report(db, access, report)
    for report_id, markdown in changes.reports_edited.items():
        report = db.get(Report, report_id)
        if report is None:
            continue
        try:
            locked = lock_and_refresh(db, report)
        except NotFoundError:
            continue
        if saved_since(locked):
            db.rollback()
            continue
        locked.markdown = markdown
        locked.updated_at = utcnow()
        db.commit()


def _undo_runs(
    db: Session,
    access: Access,
    row: AgentMessage,
    changes: TurnChanges,
    undone: CardUndone,
) -> None:
    """Cancel the turn's runs that are not terminal, their rows stay.

    The stopped runs go on the row's record, so a retry after a refused attempt
    still counts them as stopped, not kept.
    """
    stopped_earlier = (row.turn_changes or {}).get(_STOPPED_KEY, [])
    for run_id in changes.runs:
        run = db.get(Run, run_id)
        if run is None:
            continue
        if str(run_id) in stopped_earlier:
            undone.stopped_runs.append(run_id)
        elif run.status in TERMINAL_STATUSES or cancel_run(db, access, run) is None:
            undone.kept_runs.append(run_id)
        else:
            undone.stopped_runs.append(run_id)
    if undone.stopped_runs:
        db.refresh(row, with_for_update=True)
        row.turn_changes = {
            **(row.turn_changes or {}),
            _STOPPED_KEY: [str(r) for r in undone.stopped_runs],
        }
        db.commit()
