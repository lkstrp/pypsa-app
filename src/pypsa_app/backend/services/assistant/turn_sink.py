"""The in-process half of a turn, with its sink, signals and terminal writes."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NamedTuple, assert_never

from sqlalchemy import select

from pypsa_app.backend.database import begin_write, new_session
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import (
    OPEN_STATUSES,
    AgentMessage,
    AgentSession,
    MessageStatus,
    Project,
    WorkdirWrite,
)
from pypsa_app.backend.schemas.address import Address
from pypsa_app.backend.schemas.agent import (
    AgentMessageParts,
    ChangeCardPart,
    ChartPart,
    CompactionPart,
    DocumentRefPart,
    LayoutPart,
    MessageFailure,
    MessagePart,
    TablePart,
    TextPart,
    ToolCallPart,
)
from pypsa_app.backend.schemas.session_events import (
    PartFrame,
    ProjectFrame,
    Resource,
    TextDeltaFrame,
    ToolResultFrame,
    WireFrame,
)
from pypsa_app.backend.services.assistant.announce import announce_messages
from pypsa_app.backend.services.assistant.monitors import monitors_frame
from pypsa_app.backend.services.assistant.session_log import SessionLog, publish
from pypsa_app.backend.services.assistant.session_view import (
    message_frame,
    session_frame,
)
from pypsa_app.backend.services.assistant.status import settle_message
from pypsa_app.backend.services.assistant.titles import apply_title
from pypsa_app.backend.services.assistant.turn_changes import (
    TurnChanges,
    attempt_ids,
)
from pypsa_app.backend.services.assistant.turn_open import queue_handover
from pypsa_app.backend.services.projects.history import (
    commit_pending,
    record_outside,
)
from pypsa_app.backend.services.projects.publish import request_publish
from pypsa_app.backend.services.projects.template import is_unfilled
from pypsa_app.backend.workdir import history
from pypsa_app.backend.workdir.git import (
    ProjectFileError,
    changed_paths,
    commit_tree_of,
    snapshot_tree,
)
from pypsa_app.backend.workdir.paths import has_git
from pypsa_app.backend.workdir.tree import changed_after

if TYPE_CHECKING:
    import uuid
    from collections.abc import Callable, Sequence

    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.assistant.turn_types import Outcome

logger = logging.getLogger(__name__)

FINALS: dict[Outcome, MessageStatus] = {
    "complete": MessageStatus.COMPLETE,
    "error": MessageStatus.ERROR,
    "cancelled": MessageStatus.CANCELLED,
    "interrupted": MessageStatus.INTERRUPTED,
}


@dataclass(frozen=True)
class TextDelta:
    """A piece of the reply's text, extending the tail text part."""

    delta: str


@dataclass(frozen=True)
class ToolResult:
    """A tool's outcome, patching its call part's summary."""

    id: str
    summary: str
    touched: list[Resource]


@dataclass(frozen=True)
class Failed:
    """Why the turn failed, written to the row at settle. The last one wins."""

    failure: MessageFailure


@dataclass(frozen=True)
class MonitorsChanged:
    """A monitor armed by the turn: the list is published after the next commit."""


@dataclass(frozen=True)
class History:
    """The turn's new model messages, written to the row."""

    messages: list[dict[str, Any]]


@dataclass(frozen=True)
class TitleProposed:
    """Names the turn proposes, applied through the guards at commit."""

    session_title: str | None
    project_name: str | None


@dataclass(frozen=True)
class Compacted:
    """The history summary, written to the row beside a compaction part."""

    summary: str


@dataclass(frozen=True)
class NewPart:
    """A part to set: replaces its identity twin, else appends."""

    part: MessagePart


@dataclass(frozen=True)
class ChangesRecorded:
    """The turn's change record so far, written whole to the row each time."""

    record: dict[str, Any]


type TurnSignal = (
    TextDelta
    | ToolResult
    | Failed
    | MonitorsChanged
    | History
    | TitleProposed
    | Compacted
    | NewPart
    | ChangesRecorded
)

type _LiveFrame = TextDeltaFrame | PartFrame | ToolResultFrame


def place(parts: Sequence[MessagePart], part: MessagePart) -> int:
    """Return the index ``part`` takes, its identity twin's or else the end.

    A turn's layout part carries the whole plan so far, so a message keeps one. It
    keeps one chart or table part per document too, at its latest version.
    """
    for i, existing in enumerate(parts):
        if (
            (isinstance(part, LayoutPart) and isinstance(existing, LayoutPart))
            or (
                isinstance(part, ChartPart | TablePart)
                and isinstance(existing, ChartPart | TablePart)
                and Address.parse(existing.address).surface
                == Address.parse(part.address).surface
            )
            or (
                isinstance(part, ChangeCardPart)
                and isinstance(existing, ChangeCardPart)
            )
            or (
                isinstance(part, DocumentRefPart)
                and isinstance(existing, DocumentRefPart)
                and existing.document_id == part.document_id
            )
        ):
            return i
    return len(parts)


class Base(NamedTuple):
    """What a turn's changes are measured from."""

    tip: str | None
    tree: str


def workdir_tree(project_id: uuid.UUID) -> Base | None:
    """Snapshot the project's tree, None for a project without git.

    An unfilled project has none, though a failed fill can leave a checkout.
    """
    record_outside(project_id)
    with new_session() as db:
        project = db.get(Project, project_id)
        if project is None or is_unfilled(project) or not has_git(project):
            return None
        head = history.tip(project)
        return Base(head, snapshot_tree(project, head or "HEAD"))


def tip_tree(project_id: uuid.UUID) -> Base | None:
    """Return the tree of the last commit, None for a project without one."""
    with new_session() as db:
        project = db.get(Project, project_id)
        if project is None or is_unfilled(project) or not has_git(project):
            return None
        head = history.tip(project)
        return Base(head, commit_tree_of(project, head)) if head else None


def paths_since(project_id: uuid.UUID, before: Base, message_id: uuid.UUID) -> set[str]:
    """Return the workflow paths the reply changed since the ``before`` snapshot.

    A path someone else wrote through the app is theirs, unless it changed after.
    What a move of the user's HEAD brought is not the reply's either.
    """
    record_outside(project_id)
    with new_session() as db:
        project = db.get(Project, project_id)
        if project is None or not has_git(project):
            return set()
        tree = snapshot_tree(project, history.tip(project) or "HEAD")
        changed = changed_paths(project, before.tree, tree)
        if before.tip is not None:
            changed -= history.outside_paths(project, before.tip, tree)
        writes = db.scalars(
            select(WorkdirWrite)
            .where(WorkdirWrite.project_id == project_id)
            .order_by(WorkdirWrite.created_at, WorkdirWrite.id)
        )
        latest = {write.path: write for write in writes if write.path in changed}
        return changed - {
            path
            for path, write in latest.items()
            if write.message_id != message_id
            and not changed_after(project, path, write.created_at)
        }


def _turn_diff(db: Session, row: AgentMessage) -> history.TurnDiff | None:
    """Return what the commits of the reply and those it replaced changed."""
    project = row.session.project
    if project is None or not has_git(project):
        return None
    return history.turn_diff(project, attempt_ids(db, row))


def _replaced_an_untracked_attempt(db: Session, row: AgentMessage) -> bool:
    """Whether the diff holds commits of a reply that may have taken others' edits."""
    earlier = db.scalars(
        select(AgentMessage).where(AgentMessage.id.in_(attempt_ids(db, row)[:-1]))
    )
    return any(
        (reply.turn_changes or {}).get("untracked")
        and history.turn_commits(row.session.project, [reply.id])
        for reply in earlier
    )


def _dump(parts: Sequence[MessagePart]) -> dict[str, Any]:
    return AgentMessageParts(parts=list(parts)).model_dump(mode="json")


def _request_turn_publish(db: Session, row: AgentMessage) -> None:
    """Ask for the turn's workdir changes to be snapshotted, never failing the turn."""
    session = db.get(AgentSession, row.session_id)
    if session is None:
        return
    try:
        with db.begin_nested():
            request_publish(db, session.project_id, cause="turn", message_id=row.id)
    except Exception:
        logger.warning(
            "Failed to request a publish for the agent turn",
            extra={"message_id": str(row.id)},
            exc_info=True,
        )


def finalize_row(
    db: Session,
    row: AgentMessage,
    status: MessageStatus,
    parts: list[MessagePart],
    failure: MessageFailure | None,
    refusal: str | None = None,
) -> bool:
    """Settle the locked row with ``parts`` plus the snapshot's change card.

    ``refusal`` is the project history's reason for not taking the turn's files.
    True when this call won the row.
    """
    diff: history.TurnDiff | None = None
    # Until checked, so a failure offers no Undo.
    absorbed = True
    try:
        diff = _turn_diff(db, row)
        absorbed = diff is not None and _replaced_an_untracked_attempt(db, row)
    except Exception:
        logger.warning(
            "Failed to diff the agent turn's commits",
            extra={"message_id": str(row.id)},
            exc_info=True,
        )
    parts = [p for p in parts if not isinstance(p, ChangeCardPart)]
    changes = (
        TurnChanges.from_record(row.turn_changes) if row.turn_changes else TurnChanges()
    )
    restorable = diff is not None and not changes.untracked and not absorbed
    final = changes.card(db, diff, live=False, restorable=restorable, refusal=refusal)
    if final is not None:
        parts = [*parts, final]
        # A turn that only edited files noted nothing, but its card offers Undo.
        row.turn_changes = row.turn_changes or changes.to_record()
    _request_turn_publish(db, row)
    # Sessions here do not autoflush, and the guarded UPDATE must land last.
    db.flush()
    return settle_message(
        db,
        row.id,
        status,
        parts=_dump(parts),
        parts_seq=row.parts_seq,
        failure=failure.model_dump(mode="json") if failure is not None else None,
        input_tokens=row.input_tokens,
        output_tokens=row.output_tokens,
        cache_read_tokens=row.cache_read_tokens,
        cache_write_tokens=row.cache_write_tokens,
        model_messages=row.model_messages,
        compact_summary=row.compact_summary,
    )


def _lock_row(db: Session, message_id: uuid.UUID) -> AgentMessage | None:
    return db.scalars(
        select(AgentMessage).where(AgentMessage.id == message_id).with_for_update()
    ).one_or_none()


@dataclass(frozen=True)
class _Entry:
    """One put: the signal as given and the live frame it publishes, if any."""

    signal: TurnSignal
    wire: _LiveFrame | None


@dataclass
class _Landed:
    """What a flush's locked transaction changed beyond the row."""

    session: bool = False
    project_name: str | None = None
    monitors: bool = False
    queued: list[uuid.UUID] = field(default_factory=list)


class TurnSink:
    """The one fold over a turn's message, publishing frames and keeping the parts.

    It is the only publisher of the turn's frames, but the routes, claim and refusal
    publish through `announce.py`.
    """

    def __init__(
        self,
        log: SessionLog,
        session_id: uuid.UUID,
        message_id: uuid.UUID,
        *,
        parts: Sequence[MessagePart],
        handover_line: Callable[[str], str],
        window: float = 0.075,
    ) -> None:
        self._log = log
        self._session_id = session_id
        self._message_id = message_id
        self._window = window
        self._handover_line = handover_line
        self._parts: list[MessagePart] = list(parts)
        self._entries: list[_Entry] = []
        self._flushed = 0
        # Set before a flush awaits, so text merges only into entries no flush took.
        self._taken = 0
        self._failure: MessageFailure | None = None
        self._committed = False
        self._refusal: str | None = None
        self._lock = asyncio.Lock()
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self.gone = asyncio.Event()

    def put(self, signal: TurnSignal) -> None:
        """Fold ``signal`` into the parts and queue it for the next flush."""
        wire: _LiveFrame | None
        match signal:
            case TextDelta():
                self._put_delta(signal)
                return
            case NewPart(part=part):
                index = place(self._parts, part)
                self._set(index, part)
                wire = PartFrame(message_id=self._message_id, index=index, part=part)
            case Compacted():
                marker = CompactionPart(type="compaction")
                self._set(len(self._parts), marker)
                wire = PartFrame(
                    message_id=self._message_id,
                    index=len(self._parts) - 1,
                    part=marker,
                )
            case ToolResult():
                self._fill_summary(signal)
                wire = ToolResultFrame(
                    message_id=self._message_id,
                    id=signal.id,
                    summary=signal.summary,
                    touched=signal.touched,
                )
            case Failed():
                self._failure = signal.failure
                wire = None
            case History() | TitleProposed() | ChangesRecorded():
                wire = None
            case MonitorsChanged():
                wire = None
            case _:
                assert_never(signal)
        self._queue(signal, wire)

    def _queue(self, signal: TurnSignal, wire: _LiveFrame | None) -> None:
        self._entries.append(_Entry(signal, wire))
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._pump())

    def _set(self, index: int, part: MessagePart) -> None:
        if index == len(self._parts):
            self._parts.append(part)
        else:
            self._parts[index] = part

    def _put_delta(self, signal: TextDelta) -> None:
        last = self._entries[-1] if self._entries else None
        if (
            last is not None
            and isinstance(last.signal, TextDelta)
            and len(self._entries) > self._taken
        ):
            merged = TextDelta(last.signal.delta + signal.delta)
            self._entries[-1] = _Entry(
                merged, TextDeltaFrame(message_id=self._message_id, delta=merged.delta)
            )
        else:
            self._queue(
                signal, TextDeltaFrame(message_id=self._message_id, delta=signal.delta)
            )
        tail = self._parts[-1] if self._parts else None
        if isinstance(tail, TextPart):
            self._parts[-1] = TextPart(type="text", text=tail.text + signal.delta)
        else:
            self._parts.append(TextPart(type="text", text=signal.delta))

    def _fill_summary(self, signal: ToolResult) -> None:
        for i, existing in enumerate(self._parts):
            if isinstance(existing, ToolCallPart) and existing.id == signal.id:
                self._parts[i] = existing.model_copy(update={"summary": signal.summary})

    async def _pump(self) -> None:
        while self._flushed < len(self._entries) and not self.gone.is_set():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), self._window)
            if self._stop.is_set():
                return
            try:
                async with self._lock:
                    if not await self._flush(None):
                        return
            except Exception:
                logger.warning(
                    "Failed to flush agent turn events",
                    extra={"message_id": str(self._message_id)},
                    exc_info=True,
                )
                return

    async def _halt(self) -> None:
        self._stop.set()
        if self._task is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def finish(self, outcome: Outcome) -> bool:
        """Flush the rest, commit the turn's files, then settle the row and its job.

        True once the row settled. False when it was gone or already settled.
        """
        await self._halt()
        async with self._lock:
            # The commit reads the record and the summary off the streaming row,
            # and takes the history lock, so no transaction may be open.
            if not await self._flush(None):
                return False
            self._committed = await asyncio.to_thread(self._commit_files)
            return await self._flush(outcome)

    def _commit_files(self) -> bool:
        """Commit what is pending as the turn ends, False when that failed."""
        try:
            with new_session() as db:
                session = db.get(AgentSession, self._session_id)
                if session is None:
                    return True
                project_id, user_id = session.project_id, session.user_id
            commit_pending(project_id, user_id=user_id, turn_id=self._message_id)
        except ProjectFileError as exc:
            # The user has to move or ignore the file, so the card names it.
            logger.warning(
                "The project's history refused the agent turn's files",
                extra={"message_id": str(self._message_id)},
                exc_info=True,
            )
            self._refusal = exc.detail
            return False
        except Exception:
            logger.warning(
                "Failed to commit the agent turn's files",
                extra={"message_id": str(self._message_id)},
                exc_info=True,
            )
            return False
        return True

    async def aclose(self) -> None:
        """Stop the flush task without a terminal write."""
        await self._halt()

    async def _flush(self, outcome: Outcome | None) -> bool:
        if self.gone.is_set():
            return False
        taken = len(self._entries)
        batch = self._entries[self._flushed : taken]
        # A copy, so a put racing the commit never tears this flush.
        parts = list(self._parts)
        self._taken = taken
        live = [e.wire for e in batch if e.wire is not None]
        ids = await publish(self._log, self._session_id, live)
        last_id = ids[-1] if ids else None

        after = await asyncio.to_thread(self._commit, parts, batch, outcome, last_id)
        if after is None:
            self.gone.set()
            return False
        self._flushed = taken
        frames, queued = after
        await publish(self._log, self._session_id, frames)
        await announce_messages(self._log, queued)
        return True

    def _commit(
        self,
        parts: list[MessagePart],
        batch: list[_Entry],
        outcome: Outcome | None,
        last_id: str | None,
    ) -> tuple[list[WireFrame], list[uuid.UUID]] | None:
        """Return the locked transaction of one flush, then the frames it made true.

        Also the rows a handover queued, for the caller to announce.

        None when the row is gone or settled elsewhere.
        """
        with new_session() as db:
            begin_write(db)
            row = _lock_row(db, self._message_id)
            if row is None or row.status not in OPEN_STATUSES:
                # Gone or settled elsewhere: the turn is over, its job still closes.
                db.rollback()
                queue.mark_done(db, "turn", self._message_id)
                db.commit()
                return None
            landed = _Landed()
            for entry in batch:
                self._apply(db, row, entry.signal, landed)

            if last_id is not None:
                row.parts_seq = last_id
            if batch:
                row.parts = _dump(parts)
            if outcome is not None:
                status = FINALS[outcome]
                # A turn without a record names no path, so it has nothing to claim.
                if self._committed and row.turn_changes:
                    row.turn_changes = {**row.turn_changes, "committed": True}
                if not finalize_row(
                    db, row, status, parts, self._failure, self._refusal
                ):
                    db.rollback()
                    queue.mark_done(db, "turn", self._message_id)
                    db.commit()
                    return None
                if status is MessageStatus.COMPLETE:
                    landed.queued = queue_handover(
                        db, row.session, row, line=self._handover_line
                    )
                queue.mark_done(db, "turn", row.id)
            db.commit()

            frames: list[WireFrame] = []
            session = row.session
            if landed.session:
                db.refresh(session)
                frames.append(session_frame(session))
            if landed.project_name is not None:
                frames.append(
                    ProjectFrame(
                        project_id=session.project_id, name=landed.project_name
                    )
                )
            if landed.monitors:
                frames.append(monitors_frame(db, self._session_id))
            if outcome is not None:
                db.refresh(row)
                frames.append(message_frame(db, row))
            return frames, landed.queued

    @staticmethod
    def _apply(
        db: Session, row: AgentMessage, signal: TurnSignal, landed: _Landed
    ) -> None:
        """Write one signal to the locked row, noting what else it changed."""
        match signal:
            case History():
                row.model_messages = signal.messages
            case Compacted():
                row.compact_summary = signal.summary
            case ChangesRecorded():
                row.turn_changes = signal.record
            case TitleProposed():
                title, project_name = apply_title(db, row.session_id, signal)
                landed.session = landed.session or title is not None
                landed.project_name = project_name
            case MonitorsChanged():
                landed.monitors = True
            case TextDelta() | ToolResult() | Failed() | NewPart():
                pass
            case _:
                assert_never(signal)


def interrupt_turn(db: Session, message_id: uuid.UUID) -> bool:
    """Settle an open turn INTERRUPTED with its parts kept, and close its job.

    True when this call won the row. Never commits.
    """
    won = settle_message(db, message_id, MessageStatus.INTERRUPTED)
    queue.mark_done(db, "turn", message_id)
    return won
