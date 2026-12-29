"""Changing the chart an address shows, everywhere or in one place."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import event, func, select

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.models import (
    AgentMessage,
    BoardEntry,
    Document,
    DocumentVersion,
)
from pypsa_app.backend.schemas.address import Address
from pypsa_app.backend.schemas.agent import AgentMessageParts, ChartRefPart
from pypsa_app.backend.schemas.directive import chart_directive, cite_directive
from pypsa_app.backend.schemas.documents import ChartBody, ReportBody
from pypsa_app.backend.services import boards, pointers
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.documents import service as documents
from pypsa_app.backend.services.documents import store
from tests.support.agent_monitors import add_session
from tests.support.chart_world import FOLDED, ChartWorld
from tests.support.documents import add_report
from tests.support.users import admin_user, editor_access

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import ORMExecuteState, Session

    from pypsa_app.backend.schemas.pointers import AdjustedChart, ResolvedChart


class World(ChartWorld):
    """A solved record on whose board and in whose reports charts are adjusted."""

    def __init__(self, db: Session) -> None:
        super().__init__(db)
        self.slot = f"network:{self.path}#results/{FOLDED}"

    def body(self, fold: int, caption: str | None = None) -> ChartBody:
        """The slot's recipe, folded `fold` times."""
        definition = self.figure(FOLDED).definition.model_copy(update={"fold": fold})
        return ChartBody(definition=definition, caption=caption)

    def citing(self, *addresses: str, name: str = "Costs") -> str:
        """A report citing each of `addresses` under the ids `c0`, `c1`, ..."""
        lines = [cite_directive(a, f"c{i}") for i, a in enumerate(addresses)]
        return self.report(*lines, name=name)

    def markdown(self, report: str) -> str:
        found = documents.resolve(self.db, self.access, Address.parse(report))
        assert isinstance(found.body, ReportBody)
        return found.body.markdown

    def shown(self, address: str) -> ResolvedChart:
        return pointers.resolve_chart(self.db, self.access, address)

    def fold(self, address: str) -> int | None:
        return self.shown(address).definition.model_dump()["fold"]

    def stored(self) -> tuple[list[int], list[tuple[uuid.UUID, uuid.UUID | None]]]:
        """How many documents and versions there are, and what board rows point to."""
        counts = [
            self.db.scalar(select(func.count()).select_from(table))
            for table in (Document, DocumentVersion)
        ]
        rows = self.db.execute(select(BoardEntry.id, BoardEntry.document_id))
        return counts, sorted((r.id, r.document_id) for r in rows)

    def message(self, parts: dict | None = None) -> AgentMessage:
        """The reply of a new chat, which a turn's writes are noted under."""
        session = add_session(self.db, admin_user(self.db), self.project)
        message = AgentMessage(
            session_id=session.id, role="assistant", parts=parts or {}
        )
        self.db.add(message)
        self.db.commit()
        return message

    def adjust(
        self,
        address: str,
        body: ChartBody,
        scope: str | None = None,
        message_id: uuid.UUID | None = None,
        session_id: uuid.UUID | None = None,
        *,
        recaption: bool = False,
    ) -> AdjustedChart:
        return pointers.adjust_chart(
            self.db,
            self.access,
            Address.parse(address),
            body,
            scope=None if scope is None else Address.parse(scope),
            message_id=message_id,
            session_id=session_id,
            recaption=recaption,
        )


@pytest.fixture
def world(db: Session) -> World:
    return World(db)


def test_a_chart_on_a_board_and_in_a_report_changes_in_both(world: World) -> None:
    place, chart = world.placed()
    report = world.citing(chart)

    adjusted = world.adjust(place, world.body(3))

    assert world.fold(place) == 3
    assert world.fold(f"{report}#charts/c0") == 3
    assert (adjusted.address, adjusted.place, adjusted.copied) == (
        f"{chart}@2",
        place,
        False,
    )
    assert [(u.holder, u.address) for u in adjusted.uses] == [
        ("report", f"{report}#charts/c0")
    ]
    assert adjusted.rows == []


def test_only_on_the_board_leaves_the_report_as_it_was(world: World) -> None:
    place, chart = world.placed()
    report = world.citing(chart)

    adjusted = world.adjust(chart, world.body(3), scope=place)

    assert (world.fold(place), world.fold(f"{report}#charts/c0")) == (3, 2)
    assert world.shown(place).address == adjusted.address.removesuffix("@1")
    assert adjusted.address != f"{chart}@1"
    assert (adjusted.place, adjusted.copied) == (place, True)
    assert [(u.holder, u.address) for u in adjusted.uses] == [
        ("report", f"{report}#charts/c0")
    ]
    [row] = adjusted.rows
    assert (f"chart:{row.before}", row.made) == (chart, False)


def test_only_in_the_report_leaves_the_board_as_it_was(world: World) -> None:
    place, chart = world.placed()
    report = world.citing(chart, chart)

    adjusted = world.adjust(place, world.body(3), scope=f"{report}#charts/c0")

    assert world.fold(f"{report}#charts/c0") == 3
    assert (world.fold(place), world.fold(f"{report}#charts/c1")) == (2, 2)
    assert world.markdown(report).split("\n\n")[0] == cite_directive(
        adjusted.address.removesuffix("@1"), "c0"
    )
    assert world.shown(adjusted.address.removesuffix("@1")).listed
    assert (adjusted.place, adjusted.copied, adjusted.rows) == (
        f"{report}#charts/c0",
        True,
        [],
    )
    assert [u.address for u in adjusted.uses] == [place, f"{report}#charts/c1"]


def test_adjusting_a_recipe_slot_alone_leaves_the_report_citing_it_as_it_was(
    world: World,
) -> None:
    report = world.citing(world.slot)
    before = world.shown(f"{report}#charts/c0")

    adjusted = world.adjust(world.slot, world.body(3), scope=world.slot)

    after = world.shown(f"{report}#charts/c0")
    assert world.fold(world.slot) == 3
    assert (after.definition, after.title, after.caption) == (
        before.definition,
        before.title,
        before.caption,
    )
    assert after.address.startswith("chart:")
    assert after.listed
    assert after.address != adjusted.address.removesuffix("@1")


def test_a_recipe_slot_changed_everywhere_takes_the_reports_citing_it(
    world: World,
) -> None:
    report = world.citing(world.slot)
    written = world.markdown(report)

    adjusted = world.adjust(world.slot, world.body(3))

    assert (world.fold(world.slot), world.fold(f"{report}#charts/c0")) == (3, 3)
    assert world.shown(world.slot).address == adjusted.address.removesuffix("@1")
    assert world.markdown(report) == written
    [row] = adjusted.rows
    assert (row.before, row.made) == (None, True)


def test_moving_a_report_off_an_adjusted_slot_keeps_the_caption_it_showed(
    world: World,
) -> None:
    # the slot's chart has no caption, so the board shows the slot's own gist
    world.adjust(world.slot, world.body(2))
    report = world.citing(world.slot)
    before = world.shown(f"{report}#charts/c0")
    assert before.caption

    world.adjust(world.slot, world.body(3), scope=world.slot)

    after = world.shown(f"{report}#charts/c0")
    assert (after.definition, after.title, after.caption) == (
        before.definition,
        before.title,
        before.caption,
    )


def table_body() -> ChartBody:
    """A file-bound chart, which a results board cannot show."""
    definition = parse_definition(
        {"source": "table", "query": {"x": "hour"}, "files": ["panels.csv"]}
    )
    return ChartBody(definition=definition)


@pytest.mark.parametrize(
    "scope", ["board", "report_line", "newer_pin", "nowhere", "a_report"]
)
def test_a_scope_that_does_not_show_the_chart_is_refused_with_the_places(
    world: World, scope: str
) -> None:
    place, chart = world.placed()
    other_place, other = world.placed(fold=4)
    report = world.citing(chart, other)
    wrong = {
        "board": other_place,
        "report_line": f"{report}#charts/c1",
        "newer_pin": f"{chart}@7",
        "nowhere": f"{report}#charts/absent",
        "a_report": report,
    }[scope]
    before = world.stored()

    with pytest.raises(UnprocessableError) as refused:
        world.adjust(chart, world.body(3), scope=wrong)

    assert refused.value.detail == (
        f"Address {wrong!r} is not a place showing this chart. The scope is "
        f'"everywhere" or a place that does: {place}, {report}#charts/c0.'
    )
    assert world.stored() == before


@pytest.mark.parametrize("through", ["board", "report"])
def test_a_place_is_not_scoped_by_the_address_of_its_chart(
    world: World, through: str
) -> None:
    place, chart = world.placed()
    line = f"{world.citing(chart)}#charts/c0"
    before = world.stored()

    with pytest.raises(UnprocessableError, match="is not a place showing this chart"):
        world.adjust(
            place if through == "board" else line, world.body(3), scope=f"{chart}@1"
        )

    assert world.stored() == before


@pytest.mark.parametrize("target", ["slot", "placed", "placed_only_here"])
def test_a_body_the_board_cannot_show_leaves_nothing_behind(
    world: World, target: str
) -> None:
    place, chart = world.placed()
    report = world.citing(world.slot, chart)
    address, scope = {
        "slot": (world.slot, None),
        "placed": (chart, None),
        "placed_only_here": (chart, place),
    }[target]
    before = world.stored(), world.markdown(report)

    with pytest.raises(UnprocessableError, match="on the results board"):
        world.adjust(address, table_body(), scope=scope)

    assert (world.stored(), world.markdown(report)) == before


def test_a_refused_body_moves_no_report_off_the_slot(world: World) -> None:
    report = world.citing(world.slot)
    before = world.stored(), world.markdown(report)

    with pytest.raises(UnprocessableError, match="on the results board"):
        world.adjust(world.slot, table_body(), scope=world.slot)

    assert (world.stored(), world.markdown(report)) == before


@pytest.mark.parametrize(
    ("update", "frame"),
    [({"facet": "value"}, {}), ({}, {"caption": "x" * 4001})],
    ids=["definition", "caption"],
)
def test_a_report_line_the_check_refuses_can_be_adjusted(
    world: World, update: dict, frame: dict
) -> None:
    stored = world.figure(FOLDED).definition.model_copy(update=update)
    line = chart_directive(stored, frame).replace("{", '{id="c0" ', 1)
    # past the service, which refuses such a line or turns it into a citation
    report = store.add(
        world.db,
        world.project.id,
        "report",
        "Raw",
        ReportBody(markdown=line),
        author_id=None,
    )
    world.db.commit()
    place = f"report:{report.id}#charts/c0"

    world.adjust(place, world.body(3, "Short"), recaption=True)

    assert (world.fold(place), world.shown(place).caption) == (3, "Short")


def test_a_pinned_report_line_moves_its_pin_and_other_pins_stay(world: World) -> None:
    place, chart = world.placed()
    report = world.citing(f"{chart}@1", f"{chart}@1")

    adjusted = world.adjust(f"{report}#charts/c0", world.body(3))

    assert adjusted.address == f"{chart}@2"
    assert world.markdown(report) == "\n\n".join(
        [cite_directive(f"{chart}@2", "c0"), cite_directive(f"{chart}@1", "c1")]
    )
    assert world.fold(place) == 3
    assert [(u.address, u.pinned) for u in adjusted.uses] == [
        (place, False),
        (f"{report}#charts/c1", True),
    ]


def test_an_older_pin_keeps_the_title_of_its_own_version(world: World) -> None:
    drawn = documents.create(
        world.db, world.access, "chart", None, table_body(), listed=False
    )

    world.adjust(f"{drawn.address}@1", world.body(2))

    assert world.shown(f"{drawn.address}@1").title == drawn.name
    assert world.shown(drawn.address).title != drawn.name


def test_only_here_on_a_pinned_report_line_pins_the_copy(world: World) -> None:
    place, chart = world.placed()
    report = world.citing(f"{chart}@1")
    line = f"{report}#charts/c0"

    adjusted = world.adjust(line, world.body(3), scope=line)

    assert world.markdown(report) == cite_directive(adjusted.address, "c0")
    assert adjusted.address.endswith("@1")
    assert (world.fold(line), world.fold(place)) == (3, 2)


@pytest.mark.parametrize("through", ["chart", "report_line", "onto_the_board"])
def test_an_older_pin_of_a_listed_chart_is_refused(world: World, through: str) -> None:
    place, chart = world.placed()
    report = world.citing(f"{chart}@1")
    world.adjust(chart, world.body(3))
    address, scope = {
        "chart": (f"{chart}@1", None),
        "report_line": (f"{report}#charts/c0", None),
        "onto_the_board": (f"{chart}@1", place),
    }[through]
    before = world.stored()

    with pytest.raises(UnprocessableError, match=f"the newest is 2.*{chart}@2"):
        world.adjust(address, world.body(4), scope=scope)

    assert world.stored() == before


def test_an_older_pin_of_a_listed_chart_can_still_change_only_there(
    world: World,
) -> None:
    place, chart = world.placed()
    report = world.citing(f"{chart}@1")
    world.adjust(chart, world.body(3))
    line = f"{report}#charts/c0"

    world.adjust(line, world.body(4), scope=line)

    assert (world.fold(line), world.fold(place)) == (4, 3)


def test_an_older_pin_of_an_unlisted_chart_puts_the_new_version_on_top(
    world: World,
) -> None:
    drawn = documents.create(
        world.db, world.access, "chart", None, world.body(2), listed=False
    )
    world.adjust(drawn.address, world.body(3))

    adjusted = world.adjust(f"{drawn.address}@1", world.body(4))

    assert adjusted.address == f"{drawn.address}@3"
    assert world.fold(drawn.address) == 4


def test_a_copy_of_an_older_version_is_named_after_its_new_definition(
    world: World,
) -> None:
    drawn = documents.create(
        world.db, world.access, "chart", None, table_body(), listed=False
    )
    world.adjust(drawn.address, world.body(2))
    old = f"{drawn.address}@1"

    recaptioned = table_body().model_copy(update={"caption": "Again."})
    adjusted = world.adjust(old, recaptioned, scope=old)

    assert adjusted.title == drawn.name


@pytest.mark.parametrize("version", [1, 2])
def test_only_here_in_a_chat_makes_an_unlisted_chart_and_repoints_nothing(
    world: World, version: int
) -> None:
    place, chart = world.placed()
    report = world.citing(chart)
    world.adjust(chart, world.body(3))
    shown = f"{chart}@{version}"
    written = world.markdown(report)

    adjusted = world.adjust(shown, world.body(4), scope=shown)

    copy = adjusted.address.removesuffix("@1")
    assert copy != chart
    assert world.fold(copy) == 4
    assert not world.shown(copy).listed
    assert (world.fold(place), world.markdown(report)) == (3, written)
    assert (adjusted.place, adjusted.copied, adjusted.rows) == (shown, True, [])
    assert [u.address for u in adjusted.uses] == [place, f"{report}#charts/c0"]


def before_the_first_lock(db: Session, write: Callable[[Session], object]) -> None:
    """Commit `write` from another session as `db` sends its first lock, an UPDATE."""
    pending = [write]

    def write_first(statement: ORMExecuteState) -> None:
        if statement.is_update and pending:
            with new_session() as other:
                pending.pop()(other)

    event.listen(db, "do_orm_execute", write_first)


def test_the_reply_is_locked_before_the_chart(world: World) -> None:
    _, chart = world.placed()
    message_id = world.message().id
    locks: list[str] = []

    def note(state: ORMExecuteState) -> None:
        if state.is_update:
            locks.append("chart")
        elif getattr(state.statement, "_for_update_arg", None) is not None:
            locks.append("message")

    event.listen(world.db, "do_orm_execute", note)
    world.adjust(chart, world.body(3), message_id=message_id)

    assert locks[:2] == ["message", "chart"]


def test_a_report_citing_the_slot_just_before_the_locks_is_moved_off_it_too(
    world: World,
) -> None:
    world.citing(world.slot)
    kept = world.shown(world.slot).definition
    late: list[str] = []
    markdown = cite_directive(world.slot, "c0")
    before_the_first_lock(
        world.db,
        lambda other: late.append(
            add_report(other, world.project, "Late", markdown).address
        ),
    )

    world.adjust(world.slot, world.body(3), scope=world.slot)

    assert world.shown(f"{late[0]}#charts/c0").definition == kept


def test_a_report_deleted_just_before_the_locks_is_no_longer_written(
    world: World,
) -> None:
    report = world.citing(world.slot)
    before_the_first_lock(
        world.db,
        lambda other: documents.delete(
            other, world.access, uuid.UUID(Address.parse(report).id)
        ),
    )

    adjusted = world.adjust(world.slot, world.body(3), scope=world.slot)

    assert adjusted.uses == []
    assert world.fold(world.slot) == 3


def test_the_uses_leave_out_the_asking_chat(world: World) -> None:
    # only the owner of a chat is told which one it is
    world.access = editor_access(world.project, admin_user(world.db))
    _, chart = world.placed()
    card = ChartRefPart(
        type="chart-ref",
        project_id=world.project.id,
        address=Address.parse(chart),
        title="Balance",
    )
    parts = AgentMessageParts(parts=[card]).model_dump(mode="json")
    asking = world.message(parts=parts)
    other = world.message(parts=parts)

    adjusted = world.adjust(chart, world.body(3), session_id=asking.session_id)

    chats = [u.session_id for u in adjusted.uses if u.holder == "chat"]
    assert chats == [other.session_id]


def test_an_address_naming_no_chart_is_refused(world: World) -> None:
    with pytest.raises(NotFoundError):
        world.adjust(f"chart:{uuid.uuid4()}", world.body(3))


def test_a_report_line_citing_a_hidden_slot_changes_it(world: World) -> None:
    report = world.citing(world.slot)
    body = world.body(3)
    boards.remove_entry(world.db, world.access, "results", world.path, FOLDED)

    world.adjust(f"{report}#charts/c0", body)

    assert (world.fold(world.slot), world.fold(f"{report}#charts/c0")) == (3, 3)


@pytest.mark.parametrize(
    "case",
    [
        "placed_everywhere",
        "placed_on_board",
        "placed_in_report",
        "pinned_line",
        "slot_everywhere",
        "slot_on_board",
        "adjusted_slot_on_board",
    ],
)
def test_undoing_the_turn_takes_the_whole_adjustment_back(
    world: World, case: str
) -> None:
    place, chart = world.placed()
    if case == "adjusted_slot_on_board":
        world.adjust(world.slot, world.body(2))
    report = world.citing(world.slot, chart, f"{chart}@1")
    lines = [f"{report}#charts/c{i}" for i in range(3)]
    address, scope = {
        "placed_everywhere": (chart, None),
        "placed_on_board": (chart, place),
        "placed_in_report": (chart, lines[1]),
        "pinned_line": (lines[2], None),
        "slot_everywhere": (world.slot, None),
        "slot_on_board": (world.slot, world.slot),
        "adjusted_slot_on_board": (world.slot, world.slot),
    }[case]

    def state() -> tuple:
        (documents_, _), rows = world.stored()
        shown = [world.shown(a) for a in (place, world.slot, *lines)]
        return (
            documents_,
            rows,
            world.markdown(report),
            [(c.definition, c.title, c.caption) for c in shown],
        )

    before = state()
    message = world.message().id
    adjusted = world.adjust(address, world.body(5), scope, message_id=message)
    assert state() != before

    documents.undo_message(world.db, world.access, message, rows=adjusted.rows)
    world.db.commit()

    assert state() == before
