"""Surfaces opened or switched, runs started and reports made or edited by one turn."""

import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Literal, TypedDict

from sqlalchemy.orm import Session

from pypsa_app.backend.models import ProjectRole, Report, Run
from pypsa_app.backend.schemas.agent import (
    CardOpened,
    CardReport,
    CardRun,
    ChangeCardPart,
    ChangedFileEntry,
    LayoutAdd,
)
from pypsa_app.backend.services.access.policy import Access, require
from pypsa_app.backend.services.runs.live import run_label


class OpenedSurface(TypedDict):
    kind: str
    id: str
    slot: Literal["main", "side"]


@dataclass
class TurnChanges:
    """The turn's change record, persisted on its row for the card and undo.

    ``reports_edited`` maps a report to its markdown from before the turn.
    ``reports_written`` maps each report the turn made or edited to the
    markdown its last write left, so Undo can tell a later user save apart.
    ``paths`` are the workflow paths that changed while the turn's own tool
    calls ran, so Undo leaves what other writers changed between them.
    ``untracked`` is set once a snapshot around a tool call failed, after
    which ``paths`` may miss some of the turn's edits.
    """

    opened: list[OpenedSurface] = field(default_factory=list)
    switched: list[str] = field(default_factory=list)
    runs: list[uuid.UUID] = field(default_factory=list)
    reports_created: list[uuid.UUID] = field(default_factory=list)
    reports_edited: dict[uuid.UUID, str] = field(default_factory=dict)
    reports_written: dict[uuid.UUID, str] = field(default_factory=dict)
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

    def note_report_created(self, report_id: uuid.UUID) -> None:
        if report_id not in self.reports_created:
            self.reports_created.append(report_id)
            self._dirty = True

    def note_report_edited(self, report_id: uuid.UUID, previous_markdown: str) -> None:
        """Keep the first pre-turn text, and none for a report made this turn."""
        if report_id in self.reports_created or report_id in self.reports_edited:
            return
        self.reports_edited[report_id] = previous_markdown
        self._dirty = True

    def note_report_written(self, report_id: uuid.UUID, markdown: str) -> None:
        if self.reports_written.get(report_id) != markdown:
            self.reports_written[report_id] = markdown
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
            or self.reports_created
            or self.reports_edited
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
        counts: dict[Literal["main", "side"], int] = {"main": 0, "side": 0}
        for entry in self.opened:
            counts[entry["slot"]] += 1
        runs = []
        for run_id in self.runs:
            run = db.get(Run, run_id)
            runs.append(
                CardRun(run_id=run_id, name=run_label(run) if run else str(run_id))
            )
        reports = []
        for action, ids in (
            ("created", self.reports_created),
            ("edited", list(self.reports_edited)),
        ):
            for report_id in ids:
                report = db.get(Report, report_id)
                reports.append(
                    CardReport(
                        report_id=report_id,
                        title=report.name if report else str(report_id),
                        action=action,
                    )
                )
        return ChangeCardPart(
            type="change-card",
            files=files,
            from_tree=from_tree,
            to_tree=to_tree,
            restorable=restorable,
            opened=[CardOpened(slot=slot, count=n) for slot, n in counts.items() if n],
            switched=len(self.switched),
            runs=runs,
            reports=reports,
            study_steps=list(self.study_steps),
            live=live,
            undoable=not live,
        )

    def to_record(self) -> dict[str, Any]:
        return {
            "opened": [dict(o) for o in self.opened],
            "switched": list(self.switched),
            "runs": [str(r) for r in self.runs],
            "reports_created": [str(r) for r in self.reports_created],
            "reports_edited": {str(k): v for k, v in self.reports_edited.items()},
            "reports_written": {str(k): v for k, v in self.reports_written.items()},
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
            reports_created=[uuid.UUID(r) for r in record["reports_created"]],
            reports_edited={
                uuid.UUID(k): v for k, v in record["reports_edited"].items()
            },
            reports_written={
                uuid.UUID(k): v for k, v in record["reports_written"].items()
            },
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
