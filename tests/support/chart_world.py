"""A solved record on whose board and in whose reports charts are shown."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.schemas.boards import PlaceDefinition
from pypsa_app.backend.services import boards
from tests.support.documents import add_report
from tests.support.networks import add_example_project
from tests.support.users import admin_user, editor_access

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.boards import BoardFigure

# A slot the network board starts with, and one whose recipe takes a `fold`.
SHOWN = "cost-treemap"
FOLDED = "balance-horizon"


class ChartWorld:
    """The example project, with an editor's access as its owner."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.owner = admin_user(db)
        record = add_example_project(db, self.owner)
        assert record.project is not None
        self.project = record.project
        self.path = record.path
        self.access = editor_access(self.project, self.owner)

    def figure(self, entry_id: str) -> BoardFigure:
        board = boards.board(self.db, self.access, "results", self.path)
        return next(f for f in board.figures if f.entry_id == entry_id)

    def placed(self, fold: int = 2) -> tuple[str, str]:
        """A folded chart of its own on the board, as its place and address."""
        recipe = self.figure(FOLDED).definition
        item = PlaceDefinition(definition=recipe.model_copy(update={"fold": fold}))
        [placed] = boards.place_charts(
            self.db, self.access, "results", self.path, [item], None
        )
        place = f"network:{self.path}#results/{placed.entry_id}"
        return place, f"chart:{placed.document_id}"

    def report(self, *lines: str, name: str = "Costs") -> str:
        """A report holding `lines`, by its address."""
        return add_report(self.db, self.project, name, "\n\n".join(lines)).address
