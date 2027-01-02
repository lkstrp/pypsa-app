"""A run with solved member records, as its Compare board reads them."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.models import BoardEntry, ProjectRole
from pypsa_app.backend.schemas.charts import CompareChart, CompareQuery
from pypsa_app.backend.services import boards
from pypsa_app.backend.services.boards.compare import run_members
from tests.support.agent_monitors import add_run
from tests.support.networks import stamp_example_record, stamp_run_record
from tests.support.users import add_project, admin_user, editor_access

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, Run
    from pypsa_app.backend.schemas.boards import Board, PlaceDefinition, PlaceEntry
    from pypsa_app.backend.services.access.policy import Access


def run_with_members(db: Session, project: Project, count: int = 2) -> Run:
    """A run of `project` with `count` solved member records, `m0` onwards."""
    run = add_run(db, project=project, workflow="wf")
    for i in range(count):
        stamp_run_record(project, run, f"m{i}.nc", name=f"m{i}", done=True)
    return run


class CompareWorld:
    """A run with `count` solved member records, an editor and a viewer."""

    def __init__(self, db: Session, count: int = 3) -> None:
        self.db = db
        self.project: Project = add_project(db, admin_user(db))
        self.run = run_with_members(db, self.project, count)
        self.run_id = str(self.run.id)
        self.editor: Access = editor_access(self.project)
        self.viewer: Access = editor_access(self.project, role=ProjectRole.VIEWER)

    def stamp(self, name: str, *, run: bool, done: bool = True) -> str:
        if run:
            return stamp_run_record(
                self.project, self.run, f"{name}.nc", name=name, done=done
            )
        rel = f"networks/{name}.record"
        stamp_example_record(
            self.project, rel, name=name, source_path=f"{name}.nc", done=done
        )
        return rel

    def board(self, access: Access | None = None) -> Board:
        return boards.board(self.db, access or self.editor, "compare", self.run_id)

    def place(self, *items: PlaceDefinition | PlaceEntry) -> list[boards.PlacedEntry]:
        return boards.place_charts(
            self.db, self.editor, "compare", self.run_id, list(items), None
        )

    def members(self) -> list[str]:
        found = run_members(self.db, self.project, self.run)
        return [m.id for m in found.members]

    def chart(self, networks: list[str], **kw: object) -> CompareChart:
        return CompareChart(
            source="compare",
            form="stacked",
            query=CompareQuery(metric="capex", by="carrier"),
            networks=networks,
            **kw,
        )

    def rows(self) -> list[BoardEntry]:
        self.db.expire_all()
        return list(self.db.scalars(select(BoardEntry)))
