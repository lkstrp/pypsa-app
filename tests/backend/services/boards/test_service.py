"""The boards service over a real record: read, place, remove, restore."""

from __future__ import annotations

import shutil
import uuid
from typing import TYPE_CHECKING

import pytest
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import event, select

from pypsa_app.backend.errors import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    UnprocessableError,
)
from pypsa_app.backend.models import BoardEntry, Document, DocumentVersion, ProjectRole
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
from pypsa_app.backend.workdir.paths import project_dir
from tests.support.networks import (
    add_example_project,
    add_example_record,
    stamp_example_record,
)
from tests.support.users import admin_user, editor_access

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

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


@pytest.fixture
def first_look(scope: Scope) -> Scope:
    """The same board, named for the tests of what it starts with."""
    return scope


def test_showing_and_hiding_a_first_look_board_flips_its_defaults(
    first_look: Scope,
) -> None:
    scope = first_look
    shown = scope.board().figures[0].entry_id

    board = scope.restore("emissions")
    assert "emissions" in [f.entry_id for f in board.figures]
    [row] = scope.rows()
    assert (row.slug, row.document_id) == ("emissions", None)

    board = scope.remove(shown)
    assert shown in [h.slug for h in board.hidden]
    assert {r.slug for r in scope.rows()} == {"emissions", shown}

    scope.remove("emissions")
    scope.restore(shown)
    assert scope.rows() == []


def test_pointing_at_a_slot_hidden_by_default_shows_it(first_look: Scope) -> None:
    [placed] = first_look.place(PlaceEntry(entry="emissions"))

    assert placed.existing is True
    assert placed.entry_id == "emissions"
    assert "emissions" not in [h.slug for h in first_look.board().hidden]


def test_removing_an_adjusted_slot_hidden_by_default_drops_its_row(
    first_look: Scope,
) -> None:
    scope = first_look
    scope.place(PlaceEntry(entry="balance-week"))
    week = scope.figure("balance-week").definition.model_copy(update={"fold": 3})
    scope.adjust("balance-week", week)
    assert scope.figure("balance-week").origin == "adjusted"

    board = scope.remove("balance-week")

    assert "balance-week" in [h.slug for h in board.hidden]
    assert scope.rows() == []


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

    picked = {e.slug for e in NETWORK_RECIPES if e.first_look}
    assert {f.slug for f in board.figures} <= picked
    assert {h.slug for h in board.hidden}.isdisjoint(picked)
    assert "emissions" in hidden(board)


def test_the_network_board_version_follows_its_record(scope: Scope) -> None:
    before = scope.board().version
    assert scope.board().version == before

    stamp_example_record(scope.editor.project, scope.path, name="rewritten")

    assert scope.board().version != before


def test_a_placed_entry_whose_network_was_deleted_still_reads(scope: Scope) -> None:
    other = "networks/other.record"
    stamp_example_record(scope.editor.project, other, name="other")
    scope.place(PlaceDefinition(definition=variant(scope)))
    document_id = scope.rows()[0].document_id
    assert document_id is not None
    scope.rewrite_body(document_id, networks=[other])
    before = scope.board().version
    shutil.rmtree(project_dir(scope.editor.project) / other)

    after = scope.board()

    assert after.version != before


def test_skipped_entries_list_unsolved_first(db: Session) -> None:
    record = add_example_project(db, admin_user(db), done=False)
    assert record.project is not None

    board = boards.board(db, editor_access(record.project), "results", record.path)

    assert board.skipped
    assert board.skipped[0].skipped == "UNSOLVED"


def test_an_unknown_network_is_a_404(scope: Scope) -> None:
    with pytest.raises(NotFoundError):
        boards.board(scope.db, scope.editor, "results", "nope.record")


def test_a_placement_appends(scope: Scope) -> None:
    before = len(scope.board().figures)

    [placed] = scope.place(PlaceDefinition(definition=variant(scope), caption="why"))

    assert placed.origin == "asked"
    assert placed.existing is False
    assert placed.gist == "why"
    figures = scope.board().figures
    assert len(figures) == before + 1
    assert figures[-1].entry_id == placed.entry_id


DEAD_PATCH = {"series": [{"name": "AC", "lineStyle": {"width": 6}}]}


def test_a_patch_naming_a_series_the_figure_lacks_is_not_placed(scope: Scope) -> None:
    patched = variant(scope).model_copy(update={"echarts": DEAD_PATCH})

    with pytest.raises(UnprocessableError, match="draws no series named 'AC'"):
        scope.place(PlaceDefinition(definition=patched))

    assert scope.rows() == []


def test_a_stored_figure_with_such_a_patch_still_reads(scope: Scope) -> None:
    [placed] = scope.place(PlaceDefinition(definition=variant(scope)))
    document_id = scope.rows()[0].document_id
    assert document_id is not None
    scope.rewrite_body(document_id, echarts=DEAD_PATCH)

    assert scope.figure(placed.entry_id).definition.echarts == DEAD_PATCH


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


def test_remove_hides_a_slot_and_deletes_an_appended_row(scope: Scope) -> None:
    [placed] = scope.place(PlaceDefinition(definition=variant(scope)))

    board = scope.remove(SHOWN)
    assert SHOWN not in [f.entry_id for f in board.figures]
    assert hidden(board) == waiting(board, SHOWN)

    board = scope.remove(placed.entry_id)
    assert placed.entry_id not in [f.entry_id for f in board.figures]
    assert [r.slug for r in scope.rows()] == [SHOWN]

    with pytest.raises(NotFoundError):
        scope.remove("nope")


def test_removing_an_adjusted_slot_hides_it(scope: Scope) -> None:
    scope.adjust(FOLDED, variant(scope))

    board = scope.remove(FOLDED)

    assert hidden(board) == waiting(board, FOLDED)
    [row] = scope.rows()
    assert row.document_id is None


def test_restore_unhides(scope: Scope) -> None:
    scope.remove(SHOWN)

    board = scope.restore(SHOWN)

    assert hidden(board) == waiting(board)
    assert SHOWN in [f.entry_id for f in board.figures]
    with pytest.raises(NotFoundError):
        scope.restore(SHOWN)


@pytest.mark.parametrize("by", ["entry", "definition"])
def test_placing_or_pointing_at_a_hidden_slot_unhides_it(scope: Scope, by: str) -> None:
    figure = scope.figure(SHOWN)
    scope.remove(SHOWN)
    item = (
        PlaceEntry(entry=SHOWN)
        if by == "entry"
        else PlaceDefinition(definition=figure.definition)
    )

    [placed] = scope.place(item)

    assert placed.existing is True
    assert placed.entry_id == SHOWN
    assert placed.origin == "catalogue"
    assert hidden(scope.board()) == waiting(scope.board())
    assert scope.rows() == []


def test_a_bad_item_among_good_ones_writes_nothing(scope: Scope) -> None:
    good = PlaceDefinition(definition=variant(scope))
    elsewhere = PlaceDefinition(
        definition=variant(scope).model_copy(update={"networks": ["other.record"]})
    )
    unknown = PlaceEntry(entry="nope")

    for bad in (elsewhere, unknown):
        with pytest.raises((UnprocessableError, NotFoundError)):
            scope.place(good, bad)
        assert scope.rows() == []


def test_a_viewer_gets_403_on_every_write(scope: Scope) -> None:
    item = PlaceDefinition(definition=variant(scope))
    calls = [
        lambda: boards.place_charts(
            scope.db, scope.viewer, "results", scope.path, [item], None
        ),
        lambda: boards.remove_entry(
            scope.db, scope.viewer, "results", scope.path, SHOWN
        ),
        lambda: boards.restore_entry(
            scope.db, scope.viewer, "results", scope.path, SHOWN
        ),
    ]
    for call in calls:
        with pytest.raises(ForbiddenError):
            call()
    assert scope.rows() == []


def grid(path: str = "data/buses.csv") -> ChartDefinition:
    return parse_definition({"source": "grid", "query": {}, "files": [path]})


def test_a_file_bound_item_on_a_network_is_refused_pointing_at_inputs(
    scope: Scope,
) -> None:
    item = PlaceDefinition(definition=grid())

    with pytest.raises(UnprocessableError, match="inputs="):
        scope.place(PlaceDefinition(definition=variant(scope)), item)

    assert scope.rows() == []


@pytest.mark.parametrize("by", ["entry", "definition"])
def test_placing_or_pointing_at_a_catalogue_slot_is_a_no_op(
    scope: Scope, by: str
) -> None:
    item = (
        PlaceEntry(entry=FOLDED)
        if by == "entry"
        else PlaceDefinition(definition=scope.figure(FOLDED).definition)
    )

    [placed] = scope.place(item)

    assert placed.existing is True
    assert placed.entry_id == FOLDED
    assert placed.origin == "catalogue"
    assert scope.rows() == []


def test_pointing_at_a_placed_row_id_returns_it(scope: Scope) -> None:
    [first] = scope.place(PlaceDefinition(definition=variant(scope)))
    before = [r.id for r in scope.rows()]

    [placed] = scope.place(PlaceEntry(entry=first.entry_id))

    assert placed.existing is True
    assert placed.entry_id == first.entry_id
    assert placed.origin == "asked"
    assert [r.id for r in scope.rows()] == before


def test_pointing_at_an_adjusted_slot_answers_adjusted(scope: Scope) -> None:
    scope.adjust(FOLDED, variant(scope))

    [placed] = scope.place(PlaceEntry(entry=FOLDED))

    assert placed.existing is True
    assert placed.origin == "adjusted"
    assert len(scope.rows()) == 1


def test_pointing_at_a_skipped_slug_is_a_422_that_writes_nothing(db: Session) -> None:
    record = add_example_project(db, admin_user(db), done=False)
    assert record.project is not None
    access = editor_access(record.project)
    [skipped, *_] = boards.board(db, access, "results", record.path).skipped
    assert skipped.skipped == "UNSOLVED"

    with pytest.raises(UnprocessableError, match=f"Item 0.*{skipped.slug}.*UNSOLVED"):
        boards.place_charts(
            db, access, "results", record.path, [PlaceEntry(entry=skipped.slug)], None
        )

    assert db.scalars(select(BoardEntry)).all() == []


def test_pointing_at_an_unknown_entry_is_a_404_that_writes_nothing(
    scope: Scope,
) -> None:
    for entry in ("nope", str(uuid.uuid4())):
        with pytest.raises(NotFoundError, match=r"Item 0 points at .*not on the board"):
            scope.place(PlaceEntry(entry=entry))
        assert scope.rows() == []


def test_a_definition_then_a_bad_entry_writes_nothing(scope: Scope) -> None:
    with pytest.raises(NotFoundError):
        scope.place(
            PlaceDefinition(definition=variant(scope)), PlaceEntry(entry="nope")
        )

    assert scope.rows() == []


def test_a_definition_and_an_entry_in_one_batch_both_land(scope: Scope) -> None:
    placed = scope.place(
        PlaceDefinition(definition=variant(scope)), PlaceEntry(entry=SHOWN)
    )

    assert [p.existing for p in placed] == [False, True]
    assert placed[1].entry_id == SHOWN
    assert len(scope.rows()) == 1


def test_an_item_with_both_a_definition_and_an_entry_is_rejected(
    scope: Scope,
) -> None:
    adapter = TypeAdapter(PlaceItem)
    definition = variant(scope).model_dump(mode="json")

    with pytest.raises(ValidationError):
        adapter.validate_python({"definition": definition, "entry": SHOWN})
    with pytest.raises(ValidationError):
        adapter.validate_python({"entry": SHOWN, "caption": "x"})
    with pytest.raises(ValidationError):
        adapter.validate_python({"entry": ""})


def test_figure_reads_a_catalogue_slot_by_slug(scope: Scope) -> None:
    found = resolve_figure(scope.db, scope.editor, "results", scope.path, FOLDED)

    assert found == scope.figure(FOLDED)


def test_figure_reads_a_placed_entry_by_its_id(scope: Scope) -> None:
    [placed] = scope.place(PlaceDefinition(definition=variant(scope, fold=5)))

    found = resolve_figure(
        scope.db, scope.editor, "results", scope.path, placed.entry_id
    )

    assert found.entry_id == placed.entry_id
    assert found.definition == variant(scope, fold=5)


def test_figure_of_an_unknown_entry_is_not_found(scope: Scope) -> None:
    with pytest.raises(NotFoundError):
        resolve_figure(scope.db, scope.editor, "results", scope.path, "nope")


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
