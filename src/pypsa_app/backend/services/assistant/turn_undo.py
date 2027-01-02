"""Undo the last turn, deleting what it created and restoring what it edited."""

from __future__ import annotations

import uuid
from contextlib import contextmanager, nullcontext
from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.database import begin_write
from pypsa_app.backend.errors import ConflictError, ErrorCode, NotFoundError
from pypsa_app.backend.models import (
    OPEN_STATUSES,
    AgentMessage,
    AgentSession,
    Document,
    Project,
    ProjectRole,
    Run,
    utcnow,
)
from pypsa_app.backend.schemas.address import Address
from pypsa_app.backend.schemas.agent import (
    AgentMessageParts,
    CardUndone,
    ChangeCardPart,
    ChartPart,
    TablePart,
    TurnUndoResponse,
)
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.assistant.turn_changes import (
    TurnChanges,
    attempt_ids,
)
from pypsa_app.backend.services.assistant.versions import last_reply
from pypsa_app.backend.services.documents.service import undo_message
from pypsa_app.backend.services.projects.history import (
    refuse_half_rebuilt,
    user_identity,
)
from pypsa_app.backend.services.projects.locks import (
    REQUEST_LOCK_WAIT,
    history_lock,
    tool_calls_held_off,
)
from pypsa_app.backend.services.projects.publish import request_publish
from pypsa_app.backend.services.runs.control import cancel_run
from pypsa_app.backend.services.runs.live import (
    hold_off_runs,
    require_workdir_writable,
)
from pypsa_app.backend.services.runs.status import TERMINAL_STATUSES
from pypsa_app.backend.services.study.leftovers import relist_leftovers
from pypsa_app.backend.workdir.git import (
    commit_subject,
    printable_path,
    restore_paths,
)
from pypsa_app.backend.workdir.history import (
    commit_paths,
    pending_paths,
    turn_commits,
    turn_diff,
)
from pypsa_app.backend.workdir.paths import (
    has_git,
    is_half_rebuilt,
    require_git,
)

if TYPE_CHECKING:
    from collections.abc import Generator

    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.access.policy import Access


class TurnRunningError(ConflictError):
    """The turn is still open, so it can be undone once it settles."""

    code = ErrorCode.TURN_RUNNING


def undo_turn(
    db: Session, access: Access, session_id: uuid.UUID, message_id: uuid.UUID
) -> TurnUndoResponse:
    """Undo the session's last reply, once, and record it on the row and its card.

    Files go back under a commit that reverts the reply's, so history only grows.
    Raises ``ConflictError`` for a reply that is not the last one, is still open,
    has no record, or was already undone, and when files must be restored while a
    run is live on the project (the turn's runs are cancelled first, so the user can
    undo again once they stop). Raises ``UnavailableError`` while the workdir is
    only half rebuilt, and when files must be restored while a tool call of another
    turn still writes them. Nothing but that cancel is changed on a refusal,
    except that a run started after the publish request leaves that request queued.
    """
    require(access, ProjectRole.EDITOR)
    session = db.get(AgentSession, session_id)
    row = db.get(AgentMessage, message_id, with_for_update=True)
    if session is None or row is None or row.session_id != session_id:
        msg = "Message not found"
        raise NotFoundError(msg)
    # An app-owned project without a checkout still undoes documents and runs.
    if session.project.path is not None:
        require_git(session.project)
    _require_last_reply(session, row)
    record = _require_record(row)

    changes = TurnChanges.from_record(record)
    envelope = AgentMessageParts.model_validate(row.parts)
    card = next((p for p in envelope.parts if isinstance(p, ChangeCardPart)), None)
    undone = CardUndone(study_steps=list(changes.study_steps))

    project = session.project
    restores_files = (
        card is not None
        and card.restorable
        and card.commit is not None
        and project is not None
        and (has_git(project) or is_half_rebuilt(project))
    )
    # The cancel commits, so it stands when the guard refuses and a retry can pass.
    _undo_runs(db, access, row, changes, undone)
    if restores_files:
        require_workdir_writable(db, project)
    lock = _files_lock(project.id) if restores_files else nullcontext()
    # The history lock comes ahead of any row lock, so end the transaction first.
    db.commit()
    with lock:
        if restores_files:
            refuse_half_rebuilt(project)
            _request_publish_if_current(db, session, project, row)
        # Lock again and claim the undo first. Documents commit with the record, so
        # a failed file restore undoes neither.
        _lock_unless_undone(db, row)
        undone.kept_documents = undo_message(
            db, access, row.id, rows=changes.rows, shown=_drawn(envelope)
        )
        db.flush()
        left = set(
            db.scalars(select(Document.id).where(Document.id.in_(changes.documents)))
        )
        undone.deleted_documents = [d for d in changes.documents if d not in left]
        # A document deleted meanwhile rolls the lock back and drops the row lock.
        record = _lock_unless_undone(db, row)
        if restores_files:
            hold_off_runs(db, project)
            restored = _revert_files(db, access, row, card, changes, undone)
            # What was put back is no longer a change the turn has to claim.
            paths = {p: at for p, at in record["paths"].items() if p not in restored}
            record = {**record, "paths": paths}
        elif card is not None:
            undone.kept_files = _unrestored(card, changes)
        if card is not None:
            card.undone = undone
        row.parts = envelope.model_dump(mode="json")
        row.turn_changes = {**record, "undone": undone.model_dump(mode="json")}
        session.updated_at = utcnow()
        db.commit()
    return TurnUndoResponse(undone=undone)


@contextmanager
def _files_lock(project_id: uuid.UUID) -> Generator[None]:
    """Keep tool calls and commits off the files while they go back."""
    with (
        tool_calls_held_off(project_id, wait=REQUEST_LOCK_WAIT),
        history_lock(project_id),
    ):
        yield


def _require_record(row: AgentMessage) -> dict:
    """Return the record of a settled turn that was not undone yet."""
    if row.status in OPEN_STATUSES:
        msg = "The turn is still running"
        raise TurnRunningError(msg)
    record = row.turn_changes
    if not record:
        msg = "This turn recorded no changes"
        raise ConflictError(msg)
    _refuse_undone(record)
    return record


def _request_publish_if_current(
    db: Session, session: AgentSession, project: Project, row: AgentMessage
) -> None:
    """Refuse what went stale during the lock wait, then commit a publish request.

    The caller holds the history lock and goes on in the transaction this opens.
    """
    # A new turn or run does not take the history lock.
    _require_last_reply(session, row)
    _refuse_undone(row.turn_changes or {})
    require_workdir_writable(db, project)
    # Committed ahead of the revert, so no materialise resets HEAD below a commit
    # that no snapshot holds yet.
    request_publish(db, project.id, cause="write")
    db.commit()
    # SQLite has no row locks, its write lock is what holds off a new run.
    begin_write(db)


def _require_last_reply(session: AgentSession, row: AgentMessage) -> None:
    reply = last_reply(session)
    if reply is None or reply.id != row.id:
        msg = "Only the last reply can be undone"
        raise ConflictError(msg)


def _unrestored(card: ChangeCardPart, changes: TurnChanges) -> list[str]:
    """Return the files an Undo that restores none lists as kept."""
    # A card settled from a live one (a reaped turn) never diffed the files, so
    # the paths the turn's tool calls changed stand for them.
    if card.commit is None:
        return sorted(map(printable_path, changes.paths))
    return [f.path for f in card.files]


def _revert_files(
    db: Session,
    access: Access,
    row: AgentMessage,
    card: ChangeCardPart,
    changes: TurnChanges,
    undone: CardUndone,
) -> set[str]:
    """Put back what the turn's commits changed, commit that and return the paths.

    The caller holds the history lock. Pending changes to other paths stay pending.
    """
    project = row.session.project
    attempts = attempt_ids(db, row)
    diff = turn_diff(project, attempts)
    if diff is None:
        undone.kept_files = [f.path for f in card.files]
        return set()
    commits = turn_commits(project, attempts)
    restored = restore_paths(project, diff.from_tree, diff.to_tree)
    undone.restored_files = restored.restored
    undone.kept_files = [printable_path(path) for path in restored.kept]
    changed = {p for f in diff.files for p in (f.path, f.old_path) if p}
    # Cut inside the quotes, so a long subject still closes them.
    subject = commit_subject(project, diff.commit)[:65].rstrip()
    put_back = changed - set(restored.kept)
    commit_paths(
        project,
        put_back,
        author=user_identity(access.user),
        subject=f'Undo "{subject}"',
        body="".join(f"This reverts commit {sha}.\n" for sha in commits),
        trailers=[("Undoes", str(turn)) for turn in attempts],
        # Not read back from disk, where an ignore rule hides a restored file that
        # the turn's commit removed.
        tree=diff.from_tree,
    )
    # An edit of the turn that no commit took, as when the one at its end failed.
    if left := changes.paths.keys() - changed:
        uncommitted = left & pending_paths(project)
        undone.kept_files += sorted(map(printable_path, uncommitted))
    records = db.scalars(
        select(AgentMessage.turn_changes).where(AgentMessage.id.in_(attempts))
    )
    leftovers = {path for record in records if record for path in record["leftovers"]}
    relist_leftovers(db, access, row.session, put_back & leftovers)
    return put_back


def _drawn(envelope: AgentMessageParts) -> set[uuid.UUID]:
    """Return the chart and table documents the reply shows."""
    return {
        uuid.UUID(Address.parse(part.address).id)
        for part in envelope.parts
        if isinstance(part, ChartPart | TablePart)
    }


# The runs an undo attempt stopped, kept across a refused attempt.
_STOPPED_KEY = "undo_stopped_runs"


def _lock_unless_undone(db: Session, row: AgentMessage) -> dict:
    """Lock the row again and return its record, refusing a turn undone meanwhile."""
    db.refresh(row, with_for_update=True)
    record = row.turn_changes or {}
    _refuse_undone(record)
    return record


def _refuse_undone(record: dict) -> None:
    if record.get("undone") is not None:
        msg = "This turn was already undone"
        raise ConflictError(msg)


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
