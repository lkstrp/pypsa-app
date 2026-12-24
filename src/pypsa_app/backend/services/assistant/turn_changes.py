"""Surfaces opened or switched, runs started, documents and board rows a turn wrote."""

import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, TypedDict, cast

from sqlalchemy.orm import Session

from pypsa_app.backend.models import Document, ProjectRole, Run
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

if TYPE_CHECKING:
    from pypsa_app.backend.schemas.documents import DocumentKind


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
    calls ran, so Undo leaves what other writers changed between them.
    ``untracked`` is set once a snapshot around a tool call failed, after
    which ``paths`` may miss some of the turn's edits.
    """

    opened: list[OpenedSurface] = field(default_factory=list)
    switched: list[str] = field(default_factory=list)
    runs: list[uuid.UUID] = field(default_factory=list)
    documents: dict[uuid.UUID, Literal["created", "edited"]] = field(
        default_factory=dict
    )
    rows: list[RowChange] = field(default_factory=list)
    study_steps: list[str] = field(default_factory=list)
    paths: set[str] = field(default_factory=set)
    untracked: bool = False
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
        new = set(paths) - self.paths
        if new:
            self.paths |= new
            self._dirty = True

    def note_untracked(self) -> None:
        if not self.untracked:
            self.untracked = True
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
        files: list[ChangedFileEntry],
        from_tree: str | None,
        to_tree: str | None,
        *,
        live: bool,
        restorable: bool = False,
    ) -> ChangeCardPart | None:
        """Return the turn's card, None when it has no changes and no files."""
        if self.is_empty() and not files:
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
            from_tree=from_tree,
            to_tree=to_tree,
            restorable=restorable,
            tabs=[
                CardTab(kind=kind, id=surface_id, action=action)
                for (kind, surface_id), action in tabs.items()
            ],
            runs=runs,
            documents=documents,
            study_steps=list(self.study_steps),
            live=live,
            undoable=not live,
        )

    def to_record(self) -> dict[str, Any]:
        return {
            "opened": [dict(o) for o in self.opened],
            "switched": list(self.switched),
            "runs": [str(r) for r in self.runs],
            "documents": {str(k): v for k, v in self.documents.items()},
            "rows": [r.model_dump(mode="json") for r in self.rows],
            "study_steps": list(self.study_steps),
            "paths": sorted(self.paths),
            "untracked": self.untracked,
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
            paths=set(record["paths"]),
            untracked=record["untracked"],
        )


def live_card(
    db: Session, access: Access, changes: TurnChanges
) -> ChangeCardPart | None:
    """Return the card of the turn so far."""
    require(access, ProjectRole.VIEWER)
    return changes.card(db, [], None, None, live=True)
