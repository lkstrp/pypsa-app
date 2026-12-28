"""Surfaces opened or switched, runs started, documents and board rows a turn wrote."""

import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal, TypedDict, cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.models import (
    AgentMessage,
    Document,
    MessageStatus,
    ProjectRole,
    Run,
    utcnow,
)
from pypsa_app.backend.schemas.agent import (
    CardDocument,
    CardRun,
    CardTab,
    ChangeCardPart,
    ChangedFileEntry,
    LayoutAdd,
)
from pypsa_app.backend.schemas.boards import RowChange
from pypsa_app.backend.services.access.policy import Access, require
from pypsa_app.backend.services.runs.live import run_label
from pypsa_app.backend.workdir.git import printable_path

if TYPE_CHECKING:
    from pypsa_app.backend.schemas.documents import DocumentKind
    from pypsa_app.backend.workdir.history import TurnDiff


class OpenedSurface(TypedDict):
    kind: str
    id: str
    slot: Literal["main", "side"]


@dataclass
class TurnChanges:
    """The turn's change record, persisted on its row for the card and undo.

    ``documents`` maps each document the turn made or edited to which. Undo
    reads the document versions the turn wrote, not this map.
    ``rows`` are the board rows the turn made or repointed, oldest first.
    ``paths`` are the workflow paths that changed while the turn's own tool
    calls ran, each with when that was last noted, so Undo leaves what other
    writers changed between or after them.
    ``leftovers`` are the leftover workflow edits the turn reverted, which Undo
    lists again.
    ``untracked`` is set once a snapshot around a tool call failed, after
    which ``paths`` may miss some of the turn's edits.
    ``writing`` is set while a tool call that may write files is running.
    ``committed`` is set once the commit at the turn's end went through, so a
    settled turn without it may still have edits to claim.
    """

    opened: list[OpenedSurface] = field(default_factory=list)
    switched: list[str] = field(default_factory=list)
    runs: list[uuid.UUID] = field(default_factory=list)
    documents: dict[uuid.UUID, Literal["created", "edited"]] = field(
        default_factory=dict
    )
    rows: list[RowChange] = field(default_factory=list)
    study_steps: list[str] = field(default_factory=list)
    paths: dict[str, datetime] = field(default_factory=dict)
    leftovers: set[str] = field(default_factory=set)
    untracked: bool = False
    writing: bool = False
    committed: bool = False
    # Subagents run their own tool calls beside the parent's.
    _writers: int = field(default=0, repr=False, compare=False)
    _dirty: bool = field(default=False, repr=False, compare=False)

    def note_opened(self, adds: Iterable[LayoutAdd]) -> None:
        for add in adds:
            entry = OpenedSurface(
                kind=add.surface.kind, id=add.surface.id, slot=add.slot
            )
            if entry not in self.opened:
                self.opened.append(entry)
                self._dirty = True

    def note_switched(self, surfaces: Iterable[str]) -> None:
        """Keep the ``kind:id`` of each tab the turn moved to another section."""
        for surface in surfaces:
            if surface not in self.switched:
                self.switched.append(surface)
                self._dirty = True

    def note_run(self, run_id: uuid.UUID) -> None:
        if run_id not in self.runs:
            self.runs.append(run_id)
            self._dirty = True

    def note_document(
        self, document_id: uuid.UUID, action: Literal["created", "edited"]
    ) -> None:
        """Keep the first action, so a document made this turn stays created."""
        if document_id not in self.documents:
            self.documents[document_id] = action
            self._dirty = True

    def note_row(self, change: RowChange) -> None:
        self.rows.append(change)
        self._dirty = True

    def note_study(self, tool_name: str) -> None:
        self.study_steps.append(tool_name)
        self._dirty = True

    def note_paths(self, paths: Iterable[str]) -> None:
        noted = dict.fromkeys(paths, utcnow())
        if noted:
            self.paths |= noted
            self._dirty = True

    def note_leftovers(self, paths: set[str]) -> None:
        if paths:
            self.leftovers |= paths
            self._dirty = True

    def note_untracked(self) -> None:
        if not self.untracked:
            self.untracked = True
            self._dirty = True

    def start_writing(self) -> None:
        self._writers += 1
        self._set_writing()

    def stop_writing(self) -> None:
        self._writers -= 1
        self._set_writing()

    def _set_writing(self) -> None:
        writing = self._writers > 0
        if writing != self.writing:
            self.writing = writing
            self._dirty = True

    def take_dirty(self) -> bool:
        """Return whether anything changed since the last call, and reset."""
        dirty, self._dirty = self._dirty, False
        return dirty

    def is_empty(self) -> bool:
        return not (
            self.opened
            or self.switched
            or self.runs
            or self.documents
            or self.rows
            or self.study_steps
        )

    def card(
        self,
        db: Session,
        diff: "TurnDiff | None" = None,
        *,
        live: bool,
        restorable: bool = False,
        refusal: str | None = None,
    ) -> ChangeCardPart | None:
        """Return the turn's card, None when it has nothing to show.

        ``refusal`` is why the history took no commit. It counts only for a turn
        that may have edited files.
        """
        files = [
            ChangedFileEntry(
                path=printable_path(f.path),
                status=f.status,
                additions=f.additions,
                deletions=f.deletions,
            )
            for f in (diff.files if diff else [])
        ]
        uncommitted = refusal if self.paths or self.untracked else None
        changed = not self.is_empty() or bool(files)
        if not changed and uncommitted is None:
            return None
        tabs: dict[tuple[str, str], Literal["opened", "switched"]] = {
            (o["kind"], o["id"]): "opened" for o in self.opened
        }
        for surface in self.switched:
            kind, surface_id = surface.split(":", 1)
            tabs.setdefault((kind, surface_id), "switched")
        runs = []
        for run_id in self.runs:
            run = db.get(Run, run_id)
            runs.append(
                CardRun(run_id=run_id, name=run_label(run) if run else str(run_id))
            )
        noted: dict[uuid.UUID, Literal["created", "edited", "placed"]] = dict(
            self.documents
        )
        for change in self.rows:
            noted.setdefault(change.after, "placed")
        documents = []
        for document_id, action in noted.items():
            document = db.get(Document, document_id)
            if document is not None:
                documents.append(
                    CardDocument(
                        document_id=document_id,
                        kind=cast("DocumentKind", document.kind),
                        title=document.name,
                        action=action,
                    )
                )
        return ChangeCardPart(
            type="change-card",
            files=files,
            commit=diff.commit if diff else None,
            parent=diff.parent if diff else None,
            restorable=restorable,
            tabs=[
                CardTab(kind=kind, id=surface_id, action=action)
                for (kind, surface_id), action in tabs.items()
            ],
            runs=runs,
            documents=documents,
            study_steps=list(self.study_steps),
            live=live,
            undoable=changed and not live,
            uncommitted=uncommitted,
        )

    def to_record(self) -> dict[str, Any]:
        return {
            "opened": [dict(o) for o in self.opened],
            "switched": list(self.switched),
            "runs": [str(r) for r in self.runs],
            "documents": {str(k): v for k, v in self.documents.items()},
            "rows": [r.model_dump(mode="json") for r in self.rows],
            "study_steps": list(self.study_steps),
            "paths": {p: at.isoformat() for p, at in sorted(self.paths.items())},
            "leftovers": sorted(self.leftovers),
            "untracked": self.untracked,
            "writing": self.writing,
            "committed": self.committed,
        }

    @classmethod
    def from_record(cls, record: dict[str, Any]) -> "TurnChanges":
        return cls(
            opened=[OpenedSurface(**o) for o in record["opened"]],
            switched=list(record["switched"]),
            runs=[uuid.UUID(r) for r in record["runs"]],
            documents={uuid.UUID(k): v for k, v in record["documents"].items()},
            rows=[RowChange.model_validate(r) for r in record["rows"]],
            study_steps=list(record["study_steps"]),
            paths={p: datetime.fromisoformat(at) for p, at in record["paths"].items()},
            leftovers=set(record["leftovers"]),
            untracked=record["untracked"],
            writing=record["writing"],
            committed=record["committed"],
        )


def save_record(
    db: Session, access: Access, message_id: uuid.UUID, record: dict[str, Any]
) -> None:
    """Store the running turn's record ahead of the flush that would bring it."""
    require(access, ProjectRole.EDITOR)
    row = db.get(AgentMessage, message_id, with_for_update=True)
    if row is not None and row.status == MessageStatus.STREAMING:
        row.turn_changes = record
        db.commit()


def live_card(
    db: Session, access: Access, changes: TurnChanges
) -> ChangeCardPart | None:
    """Return the card of the turn so far."""
    require(access, ProjectRole.VIEWER)
    return changes.card(db, live=True)


def attempt_ids(db: Session, message: AgentMessage) -> list[uuid.UUID]:
    """Return the reply's id after those of the replies it replaced.

    An Undo answers for every attempt up to the reply it was of, also when it kept
    every file and so left no commit to say it. Those are left out.
    """
    if message.prompt_id is None:
        return [message.id]
    earlier = db.execute(
        select(AgentMessage.id, AgentMessage.turn_changes)
        .where(
            AgentMessage.prompt_id == message.prompt_id,
            AgentMessage.created_at < message.created_at,
        )
        .order_by(AgentMessage.created_at)
    )
    ids: list[uuid.UUID] = []
    for reply_id, record in earlier:
        if record and record.get("undone") is not None:
            ids.clear()
        else:
            ids.append(reply_id)
    return [*ids, message.id]
