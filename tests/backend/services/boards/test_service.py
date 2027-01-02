"""The boards service over a real record: read, place, remove, restore."""

from __future__ import annotations

import shutil
import uuid
from typing import TYPE_CHECKING

import pytest
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import delete, event, select
from sqlalchemy.dialects import postgresql

from pypsa_app.backend.errors import (
    ConflictError,
    ForbiddenError,
    NetworkConvertingError,
    NotFoundError,
    UnprocessableError,
)
from pypsa_app.backend.models import (
    BoardEntry,
    Document,
    DocumentVersion,
    ProjectRole,
    VerdictKind,
)
from pypsa_app.backend.schemas.address import Address
from pypsa_app.backend.schemas.boards import (
    PlaceAddress,
    PlaceDefinition,
    PlaceEntry,
    PlaceItem,
    RowChange,
)
from pypsa_app.backend.schemas.documents import ChartBody
from pypsa_app.backend.services import boards, pointers
from pypsa_app.backend.services.boards.service import resolve_figure
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.charts.recipes import recipes
from pypsa_app.backend.services.documents import service as documents
from pypsa_app.backend.services.networks.verdicts import read_verdicts
from pypsa_app.backend.workdir.paths import project_dir
from tests.support.boards import seed_added_rows
from tests.support.networks import (
    add_available_network,
    add_example_project,
    add_example_record,
    stamp_example_record,
)
from tests.support.users import admin_user, editor_access

if TYPE_CHECKING:
    from sqlalchemy.orm import ORMExecuteState, Session

    from pypsa_app.backend.schemas.boards import Board, BoardFigure
    from pypsa_app.backend.schemas.charts import ChartDefinition
    from pypsa_app.backend.schemas.documents import DocumentResponse
    from pypsa_app.backend.services.access.policy import Access
    from tests.support.networks import RecordedNetwork

NETWORK_RECIPES = recipes("network")


class Scope:
    """A solved record with an editor and a viewer on its project."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.record: RecordedNetwork = add_example_project(db, admin_user(db))
        assert self.record.project is not None
        self.editor: Access = editor_access(self.record.project)
        self.viewer: Access = editor_access(
            self.record.project, role=ProjectRole.VIEWER
        )
        self.path = self.record.path
        self.project = self.record.project

    def board(self) -> Board:
        return boards.board(self.db, self.editor, "results", self.path)

    def figure(self, entry_id: str) -> BoardFigure:
        return next(f for f in self.board().figures if f.entry_id == entry_id)

    def place(self, *items: PlaceItem) -> list[boards.PlacedEntry]:
        return boards.place_charts(
            self.db, self.editor, "results", self.path, list(items), None
        )

    def remove(self, entry_id: str) -> Board:
        return boards.remove_entry(self.db, self.editor, "results", self.path, entry_id)

    def restore(self, entry_id: str) -> Board:
        return boards.restore_entry(
            self.db, self.editor, "results", self.path, entry_id
        )

    def rewrite_body(self, document_id: uuid.UUID, **changes: object) -> None:
        """Change the stored definition of a document's first version."""
        version = self.db.get(DocumentVersion, (document_id, 1))
        assert version is not None
        version.body = {
            **version.body,
            "definition": {**version.body["definition"], **changes},
        }
        self.db.commit()

    def chart(
        self, definition: ChartDefinition, *, listed: bool = False
    ) -> DocumentResponse:
        """Make a chart document no board shows, as a chat does."""
        return documents.create(
            self.db,
            self.editor,
            "chart",
            "Chat chart",
            ChartBody(definition=definition),
            listed=listed,
        )

    def listed(self, document_id: uuid.UUID) -> bool:
        self.db.expire_all()
        document = self.db.get(Document, document_id)
        assert document is not None
        return document.listed

    def documents(self) -> list[Document]:
        self.db.expire_all()
        return list(self.db.scalars(select(Document)))

    def point_at(self, entry_id: str, document_id: uuid.UUID) -> RowChange:
        place = boards.address_of("results", self.path, entry_id)
        change = boards.point_at(self.db, self.editor, place, document_id)
        self.db.commit()
        return change

    def adjust(self, slug: str, definition: ChartDefinition) -> uuid.UUID:
        """Give the slot `slug` a chart of its own."""
        chart = self.chart(definition)
        self.point_at(slug, chart.id)
        return chart.id

    def rows(self) -> list[BoardEntry]:
        self.db.expire_all()
        return list(self.db.scalars(select(BoardEntry).order_by(BoardEntry.position)))

    def clear(self) -> None:
        """Back to the catalogue. A fresh record costs seconds, so tests share one."""
        self.db.execute(delete(BoardEntry))
        self.db.commit()


# Two first-look slots of the network catalogue, shown on a board from the start:
# one the tests hide, restore and point at, one whose `fold` they adjust.
SHOWN = "cost-treemap"
FOLDED = "balance-horizon"


def hidden(board: Board) -> list[str]:
    return [h.slug for h in board.hidden]


def waiting(board: Board, *also: str) -> list[str]:
    """The slots under the hidden line: of the ones the board can draw, those it
    starts without, and `also`."""
    on = {f.slug for f in board.figures} | {h.slug for h in board.hidden}
    return [
        e.slug
        for e in NETWORK_RECIPES
        if e.slug in on and (not e.first_look or e.slug in also)
    ]


@pytest.fixture
def scope(db: Session) -> Scope:
    return Scope(db)


def test_slots_are_hidden_and_shown_again(scope: Scope) -> None:
    board = scope.restore("emissions")
    assert "emissions" in [f.entry_id for f in board.figures]
    [row] = scope.rows()
    assert (row.slug, row.document_id) == ("emissions", None)

    board = scope.remove(SHOWN)
    assert SHOWN not in [f.entry_id for f in board.figures]
    assert SHOWN in hidden(board)
    assert {r.slug for r in scope.rows()} == {"emissions", SHOWN}

    scope.remove("emissions")
    board = scope.restore(SHOWN)
    assert hidden(board) == waiting(board)
    assert SHOWN in [f.entry_id for f in board.figures]
    assert scope.rows() == []

    with pytest.raises(NotFoundError):
        scope.restore(SHOWN)
    with pytest.raises(NotFoundError):
        scope.remove("nope")


def test_removing_an_appended_row_deletes_it(scope: Scope) -> None:
    [placed] = scope.place(PlaceDefinition(definition=variant(scope)))
    scope.remove(SHOWN)

    board = scope.remove(placed.entry_id)

    assert placed.entry_id not in [f.entry_id for f in board.figures]
    assert [r.slug for r in scope.rows()] == [SHOWN]


def test_removing_an_adjusted_slot_leaves_it_hidden(scope: Scope) -> None:
    scope.adjust(FOLDED, variant(scope))

    board = scope.remove(FOLDED)

    assert hidden(board) == waiting(board, FOLDED)
    [row] = scope.rows()
    assert row.document_id is None

    # A slot hidden by default needs no row to stay hidden.
    scope.clear()
    scope.place(PlaceEntry(entry="balance-week"))
    scope.adjust("balance-week", variant(scope, "balance-week"))
    assert scope.figure("balance-week").origin == "adjusted"

    board = scope.remove("balance-week")

    assert "balance-week" in hidden(board)
    assert scope.rows() == []


@pytest.fixture
def first_look(scope: Scope) -> Scope:
    """The same board, named for the tests of what it starts with."""
    return scope


def fold(figure: BoardFigure) -> int | None:
    fold: int | None = figure.definition.model_dump()["fold"]
    return fold


def variant(scope: Scope, slug: str = FOLDED, fold: int = 3) -> ChartDefinition:
    return scope.figure(slug).definition.model_copy(update={"fold": fold})


def test_a_board_opens_on_its_first_look_entries_in_catalogue_order(
    scope: Scope,
) -> None:
    board = scope.board()

    slugs = [f.slug for f in board.figures]
    order = [e.slug for e in NETWORK_RECIPES]
    assert slugs == [s for s in order if s in slugs]
    assert slugs
    assert all(f.origin == "catalogue" for f in board.figures)
    assert hidden(board) == waiting(board)
    assert board.name
    assert scope.rows() == []
    found = resolve_figure(scope.db, scope.editor, "results", scope.path, slugs[0])
    assert found == board.figures[0]
    with pytest.raises(NotFoundError):
        resolve_figure(scope.db, scope.editor, "results", scope.path, "nope")

    picked = {e.slug for e in NETWORK_RECIPES if e.first_look}
    assert {f.slug for f in board.figures} <= picked
    assert {h.slug for h in board.hidden}.isdisjoint(picked)
    assert "emissions" in hidden(board)


def test_the_version_follows_the_record_and_every_placed_one(scope: Scope) -> None:
    other = "networks/other.record"
    stamp_example_record(scope.editor.project, other, name="other")
    [placed] = scope.place(PlaceDefinition(definition=variant(scope)))
    assert placed.document_id is not None
    scope.rewrite_body(placed.document_id, networks=[other])
    before = scope.board().version
    assert scope.board().version == before

    shutil.rmtree(project_dir(scope.editor.project) / other)
    deleted = scope.board().version
    stamp_example_record(scope.editor.project, scope.path, name="rewritten")

    assert len({before, deleted, scope.board().version}) == 3


def test_skipped_entries_list_unsolved_first(db: Session) -> None:
    record = add_example_project(db, admin_user(db), done=False)
    assert record.project is not None

    board = boards.board(db, editor_access(record.project), "results", record.path)

    assert board.figures == []
    [first, *_] = board.skipped
    assert first.skipped == "UNSOLVED"
    with pytest.raises(UnprocessableError, match=f"Item 0.*{first.slug}.*UNSOLVED"):
        boards.place_charts(
            db,
            editor_access(record.project),
            "results",
            record.path,
            [PlaceEntry(entry=first.slug)],
            None,
        )
    assert db.scalars(select(BoardEntry)).all() == []


def test_a_placement_appends(scope: Scope) -> None:
    before = len(scope.board().figures)

    [placed, pointed] = scope.place(
        PlaceDefinition(definition=variant(scope, fold=5), caption="why"),
        PlaceEntry(entry=SHOWN),
    )

    assert (placed.origin, placed.existing, placed.gist) == ("asked", False, "why")
    assert (pointed.entry_id, pointed.existing) == (SHOWN, True)
    figures = scope.board().figures
    assert len(figures) == before + 1
    assert figures[-1].entry_id == placed.entry_id
    found = resolve_figure(
        scope.db, scope.editor, "results", scope.path, placed.entry_id
    )
    assert found == figures[-1]
    assert found.definition == variant(scope, fold=5)

    # A stored patch the figure no longer matches still reads.
    assert placed.document_id is not None
    scope.rewrite_body(placed.document_id, echarts=DEAD_PATCH)
    assert scope.figure(placed.entry_id).definition.echarts == DEAD_PATCH


DEAD_PATCH = {"series": [{"name": "AC", "lineStyle": {"width": 6}}]}


def test_pointing_an_unadjusted_slot_at_a_chart_makes_its_row(scope: Scope) -> None:
    slugs = [f.slug for f in scope.board().figures]
    title = scope.figure(FOLDED).title
    chart = scope.chart(variant(scope))

    change = scope.point_at(FOLDED, chart.id)

    [row] = scope.rows()
    assert (row.slug, row.document_id) == (FOLDED, chart.id)
    assert (change.entry_id, change.before, change.after, change.made) == (
        row.id,
        None,
        chart.id,
        True,
    )
    assert scope.listed(chart.id) is True
    assert [f.slug for f in scope.board().figures] == slugs
    shown = scope.figure(FOLDED)
    assert (shown.origin, shown.title, fold(shown)) == ("adjusted", title, 3)


def test_pointing_a_row_at_another_chart_keeps_its_place(scope: Scope) -> None:
    [first, _] = scope.place(
        PlaceDefinition(definition=variant(scope, fold=3)),
        PlaceDefinition(definition=variant(scope, fold=4)),
    )
    ids = [f.entry_id for f in scope.board().figures]
    chart = scope.chart(variant(scope, fold=5))

    change = scope.point_at(first.entry_id, chart.id)

    assert (change.before, change.after, change.made) == (
        first.document_id,
        chart.id,
        False,
    )
    assert [f.entry_id for f in scope.board().figures] == ids
    shown = scope.figure(first.entry_id)
    assert (shown.origin, fold(shown)) == ("adjusted", 5)


@pytest.mark.parametrize(
    ("entry", "chart", "error", "match"),
    [
        (FOLDED, "shown", ConflictError, "already shows"),
        (FOLDED, "files", UnprocessableError, "file-bound"),
        ("nope", "new", NotFoundError, "No entry 'nope'"),
    ],
)
def test_a_refused_pointer_writes_nothing(
    scope: Scope, entry: str, chart: str, error: type[Exception], match: str
) -> None:
    [placed] = scope.place(PlaceDefinition(definition=variant(scope)))
    assert placed.document_id is not None
    definition = grid() if chart == "files" else variant(scope, fold=5)
    document_id = placed.document_id if chart == "shown" else scope.chart(definition).id

    with pytest.raises(error, match=match):
        scope.point_at(entry, document_id)

    scope.db.rollback()
    assert [r.document_id for r in scope.rows()] == [placed.document_id]


def test_pointing_takes_the_editor_role(scope: Scope) -> None:
    chart = scope.chart(variant(scope))
    place = boards.address_of("results", scope.path, FOLDED)

    with pytest.raises(ForbiddenError):
        boards.point_at(scope.db, scope.viewer, place, chart.id)


def test_a_chart_adjusting_a_slot_the_board_no_longer_draws_is_refused(
    scope: Scope,
) -> None:
    chart = scope.chart(variant(scope))
    scope.db.add(
        BoardEntry(
            project_id=scope.project.id,
            scope_kind="results",
            scope_id=scope.path,
            position=0,
            slug="gone",
            document_id=chart.id,
            origin="adjusted",
        )
    )
    scope.db.commit()

    with pytest.raises(UnprocessableError, match="adjusts 'gone'"):
        scope.place(PlaceAddress(address=f"chart:{chart.id}"))


def test_a_refused_item_keeps_the_whole_batch_off_the_board(scope: Scope) -> None:
    good = PlaceDefinition(definition=variant(scope))
    other = variant(scope, fold=4)
    refused: list[tuple[PlaceItem, type[Exception], str | None]] = [
        (
            PlaceDefinition(
                definition=other.model_copy(update={"echarts": DEAD_PATCH})
            ),
            UnprocessableError,
            "draws no series named 'AC'",
        ),
        (
            PlaceDefinition(
                definition=other.model_copy(update={"networks": ["other.record"]})
            ),
            NotFoundError,
            None,
        ),
        (PlaceDefinition(definition=grid()), UnprocessableError, "inputs="),
        *(
            (
                PlaceEntry(entry=entry),
                NotFoundError,
                r"Item 1 points at .*not on the board",
            )
            for entry in ("nope", str(uuid.uuid4()))
        ),
    ]

    for item, error, message in refused:
        with pytest.raises(error, match=message):
            scope.place(good, item)
        assert scope.rows() == [], item


def test_pointing_at_a_figure_shows_it_and_writes_no_definition(scope: Scope) -> None:
    """By its entry or by an equal definition, shown, hidden or hidden by default."""
    folded = PlaceDefinition(definition=scope.figure(FOLDED).definition)
    shown = PlaceDefinition(definition=scope.figure(SHOWN).definition)
    for slug, hide_first, item in (
        (FOLDED, False, PlaceEntry(entry=FOLDED)),
        (FOLDED, False, folded),
        (SHOWN, True, PlaceEntry(entry=SHOWN)),
        (SHOWN, True, shown),
    ):
        if hide_first:
            scope.remove(slug)

        [placed] = scope.place(item)

        assert (placed.entry_id, placed.existing) == (slug, True)
        assert placed.origin == "catalogue"
        assert hidden(scope.board()) == waiting(scope.board())
        assert scope.rows() == []

    [placed] = scope.place(PlaceEntry(entry="emissions"))
    assert (placed.entry_id, placed.existing) == ("emissions", True)
    assert "emissions" not in hidden(scope.board())


def test_pointing_at_a_placed_or_adjusted_figure_returns_it(scope: Scope) -> None:
    [first] = scope.place(PlaceDefinition(definition=variant(scope)))
    scope.adjust(FOLDED, variant(scope, fold=4))
    before = [r.id for r in scope.rows()]

    [asked, adjusted] = scope.place(
        PlaceEntry(entry=first.entry_id), PlaceEntry(entry=FOLDED)
    )

    assert (asked.entry_id, asked.origin, asked.existing) == (
        first.entry_id,
        "asked",
        True,
    )
    assert (adjusted.origin, adjusted.existing) == ("adjusted", True)
    assert [r.id for r in scope.rows()] == before


def grid(path: str = "data/buses.csv") -> ChartDefinition:
    return parse_definition({"source": "grid", "query": {}, "files": [path]})


def test_a_placement_creates_a_chart_document_and_a_row(scope: Scope) -> None:
    [placed] = scope.place(PlaceDefinition(definition=variant(scope), caption="why"))

    assert placed.document == "created"
    [document] = scope.documents()
    assert document.id == placed.document_id
    assert document.kind == "chart"
    [row] = scope.rows()
    assert row.document_id == document.id
    shown = scope.figure(placed.entry_id)
    assert shown.document is not None
    assert shown.document.id == document.id
    assert shown.document.version.number == 1
    assert shown.title == document.name
    assert shown.gist == "why"


def test_a_definition_already_on_the_board_creates_nothing(scope: Scope) -> None:
    scope.place(PlaceDefinition(definition=variant(scope)))

    [again] = scope.place(PlaceDefinition(definition=variant(scope)))

    assert again.existing is True
    assert again.document is None
    assert len(scope.documents()) == 1


def test_a_bad_second_item_leaves_no_document_and_no_row(scope: Scope) -> None:
    bad = PlaceEntry(entry="nope")

    with pytest.raises(NotFoundError):
        scope.place(PlaceDefinition(definition=variant(scope, fold=5)), bad)

    assert scope.documents() == []
    assert scope.rows() == []


def test_removing_a_figure_keeps_its_document(scope: Scope) -> None:
    [placed] = scope.place(PlaceDefinition(definition=variant(scope)))
    scope.adjust(FOLDED, variant(scope, fold=5))

    scope.remove(placed.entry_id)
    scope.remove(FOLDED)

    assert len(scope.documents()) == 2
    assert [r.document_id for r in scope.rows()] == [None]


def test_deleting_a_chart_leaves_a_missing_row_that_you_can_remove(
    scope: Scope,
) -> None:
    [placed] = scope.place(PlaceDefinition(definition=variant(scope)))
    assert placed.document_id is not None

    documents.delete(scope.db, scope.editor, placed.document_id)

    board = scope.board()
    assert board.missing == [placed.entry_id]
    assert placed.entry_id not in [f.entry_id for f in board.figures]
    assert scope.remove(placed.entry_id).missing == []
    assert scope.rows() == []


def test_deleting_an_adjusted_slots_chart_shows_the_recipe_again(
    scope: Scope,
) -> None:
    default = fold(scope.figure(FOLDED))
    document_id = scope.adjust(FOLDED, variant(scope))

    documents.delete(scope.db, scope.editor, document_id)

    assert scope.rows() == []
    assert fold(scope.figure(FOLDED)) == default
    assert scope.board().missing == []


def test_reorder_works_with_a_missing_row_present(scope: Scope) -> None:
    first, gone, last = scope.place(
        *(PlaceDefinition(definition=variant(scope, fold=n)) for n in (5, 6, 7))
    )
    assert gone.document_id is not None
    documents.delete(scope.db, scope.editor, gone.document_id)
    order = [last.entry_id, first.entry_id]

    board = boards.reorder(scope.db, scope.editor, "results", scope.path, order)

    assert [f.entry_id for f in board.figures if f.slug is None] == order
    assert board.missing == [gone.entry_id]
    assert [str(r.id) for r in scope.rows()] == [*order, gone.entry_id]


@pytest.mark.parametrize("slug", ["emissions", FOLDED])
def test_deleting_an_adjustment_keeps_the_slot_as_the_user_flipped_it(
    scope: Scope, slug: str
) -> None:
    shown = slug != FOLDED
    if shown:
        scope.restore(slug)
    definition = resolve_figure(
        scope.db, scope.editor, "results", scope.path, slug
    ).definition.model_copy(update={"title": "Adjusted", "fold": 5})
    if not shown:
        scope.remove(slug)
    document_id = scope.adjust(slug, definition)

    documents.delete(scope.db, scope.editor, document_id)

    assert (slug in [f.slug for f in scope.board().figures]) is shown


def test_a_document_saved_elsewhere_changes_the_board_version(scope: Scope) -> None:
    [placed] = scope.place(PlaceDefinition(definition=variant(scope)))
    before = scope.board().version
    assert placed.document_id is not None
    body = ChartBody(definition=variant(scope, fold=6))

    documents.save(scope.db, scope.editor, placed.document_id, version=1, body=body)

    assert scope.board().version != before


def test_a_board_read_loads_its_rows_and_documents_once(scope: Scope) -> None:
    scope.place(PlaceDefinition(definition=variant(scope)))
    statements: list[str] = []

    def capture(_conn, _cursor, statement, *_rest) -> None:
        statements.append(statement)

    engine = scope.db.get_bind()
    event.listen(engine, "before_cursor_execute", capture)
    try:
        scope.board()
    finally:
        event.remove(engine, "before_cursor_execute", capture)

    for table in ("board_entries", "documents", "document_versions"):
        assert sum(f"FROM {table} " in s for s in statements) == 1, table


def test_a_save_the_board_would_not_place_is_refused(scope: Scope) -> None:
    [placed] = scope.place(PlaceDefinition(definition=variant(scope)))
    assert placed.document_id is not None
    elsewhere = variant(scope).model_copy(update={"networks": ["other.record"]})

    with pytest.raises((UnprocessableError, NotFoundError)):
        documents.save(
            scope.db,
            scope.editor,
            placed.document_id,
            version=1,
            body=ChartBody(definition=elsewhere),
        )

    assert scope.figure(placed.entry_id).definition == variant(scope)


def test_a_restore_the_board_would_not_place_is_refused(scope: Scope) -> None:
    here = variant(scope)
    other = add_example_record(scope.project, "networks/other.record")
    elsewhere = here.model_copy(update={"networks": [other]})
    chart = scope.chart(elsewhere)
    documents.save(
        scope.db, scope.editor, chart.id, version=1, body=ChartBody(definition=here)
    )
    [placed] = scope.place(PlaceAddress(address=f"chart:{chart.id}"))

    with pytest.raises(UnprocessableError, match="does not draw the network"):
        documents.restore(scope.db, scope.editor, chart.id, 1)

    assert scope.figure(placed.entry_id).definition == here
    assert documents.read(scope.db, scope.editor, chart.id).version.number == 2


def test_a_restore_that_repeats_another_figure_keeps_both(scope: Scope) -> None:
    first = variant(scope)
    [x] = scope.place(PlaceDefinition(definition=first))
    second = first.model_copy(update={"fold": 4})
    assert x.document_id is not None
    body = ChartBody(definition=second)
    documents.save(scope.db, scope.editor, x.document_id, version=1, body=body)
    [y] = scope.place(PlaceDefinition(definition=first))

    documents.restore(scope.db, scope.editor, x.document_id, 1)

    assert scope.figure(x.entry_id).definition == first
    assert scope.figure(y.entry_id).definition == first
    scope.remove(y.entry_id)
    assert scope.figure(x.entry_id).definition == first


def test_uses_answers_addresses_the_board_resolves(scope: Scope) -> None:
    [placed] = scope.place(PlaceDefinition(definition=variant(scope)))
    slot = scope.adjust(FOLDED, variant(scope, fold=5))
    assert placed.document_id is not None

    for entry_id, document_id in (
        (placed.entry_id, placed.document_id),
        (FOLDED, slot),
    ):
        address = Address.parse(f"chart:{document_id}")
        [use] = pointers.uses_of(scope.db, scope.editor, address)
        assert use.holder == "board"
        assert use.address == (f"network:{scope.path}#results/{entry_id}")
        assert use.address is not None
        found = boards.resolve_address(
            scope.db, scope.editor, Address.parse(use.address)
        )
        assert found.entry_id == entry_id
        assert found.document is not None
        assert found.document.id == document_id


def test_a_stored_figure_already_on_the_board_reports_its_document(
    scope: Scope,
) -> None:
    [first] = scope.place(PlaceDefinition(definition=variant(scope)))

    [again] = scope.place(PlaceDefinition(definition=variant(scope)))

    assert again.existing is True
    assert again.document_id == first.document_id


def test_placing_a_chart_by_its_address_points_a_row_at_it_and_lists_it(
    scope: Scope,
) -> None:
    chart = scope.chart(variant(scope))

    [placed] = scope.place(PlaceAddress(address=f"chart:{chart.id}"))

    assert placed.existing is False
    assert placed.document_id == chart.id
    assert placed.document is None
    [row] = scope.rows()
    assert (row.slug, row.document_id) == (None, chart.id)
    change = placed.row
    assert change is not None
    assert (change.entry_id, change.before, change.after, change.made) == (
        row.id,
        None,
        chart.id,
        True,
    )
    assert scope.listed(chart.id) is True
    assert [d.id for d in scope.documents()] == [chart.id]
    assert scope.figure(placed.entry_id).definition == variant(scope)


def test_placing_a_chart_already_on_the_board_returns_its_row(scope: Scope) -> None:
    chart = scope.chart(variant(scope))
    item = PlaceAddress(address=f"chart:{chart.id}")
    [first] = scope.place(item)

    [again] = scope.place(item)

    assert again.existing is True
    assert again.row is None
    assert (again.entry_id, again.document_id) == (first.entry_id, chart.id)
    assert len(scope.rows()) == 1


def test_a_chart_placed_on_two_boards_is_one_document(scope: Scope) -> None:
    other = add_example_record(scope.project, "other.record")
    both = variant(scope).model_copy(
        update={"networks": [scope.path, other], "facet": "network"}
    )
    chart = scope.chart(both)
    item = PlaceAddress(address=f"chart:{chart.id}")

    [here] = scope.place(item)
    [there] = boards.place_charts(
        scope.db, scope.editor, "results", other, [item], None
    )

    assert (here.document_id, there.document_id) == (chart.id, chart.id)
    assert [r.document_id for r in scope.rows()] == [chart.id, chart.id]
    assert [d.id for d in scope.documents()] == [chart.id]


def test_a_chart_the_board_cannot_draw_is_refused_and_stays_unlisted(
    scope: Scope,
) -> None:
    chart = scope.chart(grid())
    good = PlaceDefinition(definition=variant(scope))

    with pytest.raises(UnprocessableError, match="Item 1 is file-bound"):
        scope.place(good, PlaceAddress(address=f"chart:{chart.id}"))

    assert scope.rows() == []
    assert scope.listed(chart.id) is False


def test_a_board_takes_a_pin_only_when_it_shows_the_newest_body(
    scope: Scope,
) -> None:
    chart = scope.chart(variant(scope))
    for number, body_fold in ((1, 4), (2, 3)):
        body = ChartBody(definition=variant(scope, fold=body_fold))
        documents.save(scope.db, scope.editor, chart.id, version=number, body=body)

    with pytest.raises(UnprocessableError, match=f"chart:{chart.id}@3"):
        scope.place(PlaceAddress(address=f"chart:{chart.id}@2"))
    assert scope.rows() == []

    [placed] = scope.place(PlaceAddress(address=f"chart:{chart.id}@1"))

    assert placed.document_id == chart.id
    shown = scope.figure(placed.entry_id).document
    assert shown is not None
    assert shown.version.number == 3


@pytest.mark.parametrize(
    "address",
    [
        "network:{path}#results/balance-horizon",
        "report:{chart}",
        "chart:balance-horizon",
        "balance-horizon",
    ],
)
def test_a_board_places_only_a_chart_address(scope: Scope, address: str) -> None:
    text = address.format(path=scope.path, chart=uuid.uuid4())

    with pytest.raises(UnprocessableError, match=r"'chart:<uuid>@<n>'"):
        scope.place(PlaceAddress(address=text))


@pytest.mark.parametrize(
    ("pin", "match"), [("", "Item 0: no chart"), ("@9", "the newest is 1")]
)
def test_placing_a_chart_that_is_not_there_is_not_found(
    scope: Scope, pin: str, match: str
) -> None:
    chart = scope.chart(variant(scope)).id if pin else uuid.uuid4()

    with pytest.raises(NotFoundError, match=match):
        scope.place(PlaceAddress(address=f"chart:{chart}{pin}"))

    assert scope.rows() == []


def test_an_item_is_either_a_definition_or_an_entry() -> None:
    adapter = TypeAdapter(PlaceItem)
    definition = grid().model_dump(mode="json")

    for item in (
        {"definition": definition, "entry": SHOWN},
        {"entry": SHOWN, "caption": "x"},
        {"entry": ""},
    ):
        with pytest.raises(ValidationError):
            adapter.validate_python(item)
    assert adapter.validate_python({"definition": definition})


def variants(scope: Scope, count: int) -> list[PlaceDefinition]:
    """Return `count` items the board does not draw yet."""
    drawn = fold(scope.figure(FOLDED))
    folds = [n for n in range(1, 24) if n != drawn][:count]
    return [PlaceDefinition(definition=variant(scope, fold=n)) for n in folds]


def fill(scope: Scope, count: int) -> None:
    seed_added_rows(scope.db, scope.project.id, scope.board().scope_id, count)


def test_one_placement_holds_at_most_20_figures(scope: Scope) -> None:
    with pytest.raises(UnprocessableError, match="at most 20"):
        scope.place(*variants(scope, 21))
    assert (scope.rows(), scope.documents()) == ([], [])

    assert len(scope.place(*variants(scope, 20))) == 20
    assert len(scope.rows()) == 20


def test_a_batch_crossing_200_added_figures_places_nothing(scope: Scope) -> None:
    fill(scope, 199)

    with pytest.raises(UnprocessableError, match="at most 200"):
        scope.place(*variants(scope, 2))

    assert (len(scope.rows()), scope.documents()) == (199, [])


def test_figures_added_while_waiting_for_the_board_count(scope: Scope) -> None:
    [item] = variants(scope, 1)

    # Another request fills the board before this one gets the project's lock.
    def fill_first(state: ORMExecuteState) -> None:
        sql = str(state.statement.compile(dialect=postgresql.dialect()))
        if "FROM projects" in sql and "FOR UPDATE" in sql:
            fill(scope, 200)

    event.listen(scope.db, "do_orm_execute", fill_first)

    with pytest.raises(UnprocessableError, match="at most 200"):
        scope.place(item)
    assert scope.documents() == []


def test_a_full_board_still_shows_and_hides_what_it_has(scope: Scope) -> None:
    fill(scope, 199)
    [item] = variants(scope, 1)
    [last] = scope.place(item)
    assert len(scope.rows()) == 200

    assert SHOWN in hidden(scope.remove(SHOWN))
    assert SHOWN not in hidden(scope.restore(SHOWN))
    assert "emissions" not in hidden(scope.restore("emissions"))

    address = f"chart:{last.document_id}"
    [by_chart, by_definition] = scope.place(PlaceAddress(address=address), item)
    assert [(p.entry_id, p.existing) for p in (by_chart, by_definition)] == [
        (last.entry_id, True)
    ] * 2


def test_a_board_version_asks_for_nothing(scope: Scope) -> None:
    other = add_available_network(scope.db, scope.project, "other.nc")
    [placed] = scope.place(PlaceDefinition(definition=variant(scope)))
    assert placed.document_id is not None
    scope.rewrite_body(placed.document_id, networks=[other])

    assert scope.board().version == scope.board().version
    scope.db.rollback()

    assert read_verdicts(scope.db, scope.project)["other.nc"].kind is (
        VerdictKind.NETWORK
    )


@pytest.mark.parametrize("via", ["place", "point", "save"])
def test_a_write_naming_an_available_network_asks_and_writes_nothing(
    scope: Scope, via: str
) -> None:
    other = add_available_network(scope.db, scope.project, "other.nc")
    [placed] = scope.place(PlaceDefinition(definition=variant(scope)))
    assert placed.document_id is not None
    body = variant(scope).model_dump(mode="json") | {"networks": [scope.path, other]}
    definition = parse_definition(body)
    spare = scope.chart(definition).id
    rows = [r.document_id for r in scope.rows()]

    def save() -> None:
        documents.save(
            scope.db,
            scope.editor,
            placed.document_id,
            body=ChartBody(definition=definition),
            version=1,
        )

    writes = {
        "place": lambda: scope.place(PlaceAddress(address=f"chart:{spare}")),
        "point": lambda: scope.point_at(FOLDED, spare),
        "save": save,
    }
    with pytest.raises(NetworkConvertingError):
        writes[via]()
    scope.db.rollback()

    assert [r.document_id for r in scope.rows()] == rows
    assert read_verdicts(scope.db, scope.project)["other.nc"].kind is (
        VerdictKind.FAILED
    )


def test_a_network_converted_meanwhile_refuses_the_write_it_rolled_back(
    scope: Scope,
) -> None:
    items = PlaceDefinition(definition=variant(scope))
    record = project_dir(scope.project) / scope.path
    aside = record.with_name("aside")
    record.rename(aside)
    # Converted between the board's first look and the ask, which rolls back first.
    event.listen(
        scope.db, "after_rollback", lambda _db: aside.rename(record), once=True
    )

    with pytest.raises(NetworkConvertingError):
        scope.place(items)
