"""Undoing the last turn, so its documents, runs and workflow files go back."""

from __future__ import annotations

import subprocess
import uuid
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import delete, event, select

from pypsa_app.backend.agent import charts_tools
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import ConflictError, ErrorCode, UnprocessableError
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.jobs.queue import claim_job
from pypsa_app.backend.models import (
    AgentMessage,
    BoardEntry,
    Document,
    DocumentVersion,
    MessageStatus,
    Project,
    Run,
    RunStatus,
    StorePublishRequest,
)
from pypsa_app.backend.schemas.agent import (
    AgentMessageParts,
    CardUndone,
    ChangeCardPart,
    ChangedFileEntry,
    ChartPart,
    TablePart,
)
from pypsa_app.backend.schemas.boards import (
    PlaceAddress,
    PlaceDefinition,
    RowChange,
)
from pypsa_app.backend.schemas.directive import (
    chart_directive,
    cite_directive,
    definition_payload,
)
from pypsa_app.backend.schemas.documents import ChartBody, ReportBody
from pypsa_app.backend.services import boards
from pypsa_app.backend.services.assistant.turn_changes import TurnChanges
from pypsa_app.backend.services.assistant.turn_sink import (
    snapshot_turn,
    snapshot_turn_base,
)
from pypsa_app.backend.services.assistant.turn_undo import undo_turn
from pypsa_app.backend.services.boards.service import resolve_figure
from pypsa_app.backend.services.documents import service as documents
from pypsa_app.backend.services.documents import store
from pypsa_app.backend.services.pointers import resolve_chart
from pypsa_app.backend.workdir.git import (
    diff_summary,
    head_sha_at,
    restore_paths,
    snapshot_tree,
)
from tests.support.agent import deps_for, run_context
from tests.support.agent_monitors import add_run, add_session
from tests.support.documents import table_body
from tests.support.git import clone_seeded
from tests.support.networks import add_example_project
from tests.support.settings import settings_override
from tests.support.turns import add_prompt, add_reply
from tests.support.users import add_project, admin_user, editor_access

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import ORMExecuteState, Session

    from pypsa_app.backend.schemas.boards import Board, PlaceItem
    from pypsa_app.backend.schemas.charts import ChartDefinition


class _Chat:
    """A session with one prompt, whose replies carry a turn record."""

    def __init__(self, db: Session) -> None:
        self.db = db
        user = admin_user(db)
        self.project = add_project(db, user)
        self.access = editor_access(self.project)
        self.session = add_session(db, user, self.project)
        self.prompt = add_prompt(db, self.session)

    def reply(
        self,
        changes: TurnChanges | None,
        *,
        trees: tuple[str, str] | None = None,
        files: list[ChangedFileEntry] | None = None,
        status: MessageStatus = MessageStatus.COMPLETE,
        restorable: bool = True,
    ) -> AgentMessage:
        return add_reply(
            self.db,
            self.prompt,
            changes,
            trees=trees,
            files=files,
            status=status,
            restorable=restorable,
        )

    def report(
        self, markdown: str = "", *, turn: AgentMessage | None = None
    ) -> uuid.UUID:
        """Create a report, as the turn's assistant save when ``turn`` is given."""
        made = documents.create(
            self.db,
            self.access,
            "report",
            "R",
            {"markdown": markdown},
            message_id=None if turn is None else turn.id,
        )
        return made.id

    def write(
        self, document_id: uuid.UUID, markdown: str, *, turn: AgentMessage | None = None
    ) -> None:
        """Save a report's text on top of its newest version."""
        newest = store.current(self.db, [document_id])[document_id].number
        documents.save(
            self.db,
            self.access,
            document_id,
            version=newest,
            body={"markdown": markdown},
            message_id=None if turn is None else turn.id,
        )

    def text(self, document_id: uuid.UUID) -> str:
        self.db.expire_all()
        return store.current(self.db, [document_id])[document_id].body["markdown"]

    def run(self, status: RunStatus) -> Run:
        return add_run(self.db, project=self.project, status=status, exit_code=None)


@pytest.fixture
def chat(engine_db: Session) -> _Chat:
    return _Chat(engine_db)


def _own(*paths: str) -> TurnChanges:
    """A record whose tool calls changed ``paths``."""
    changes = TurnChanges()
    changes.note_paths(paths)
    return changes


def _card(row: AgentMessage) -> ChangeCardPart:
    parts = AgentMessageParts.model_validate(row.parts).parts
    return next(p for p in parts if isinstance(p, ChangeCardPart))


def test_undo_deletes_the_documents_the_turn_created(chat: _Chat) -> None:
    row = chat.reply(TurnChanges())
    made = chat.report("fresh", turn=row)
    gone = chat.report("already deleted", turn=row)
    documents.delete(chat.db, chat.access, gone)

    undone = undo_turn(chat.db, chat.access, chat.session.id, row.id).undone

    chat.db.expire_all()
    assert chat.db.get(Document, made) is None
    assert undone.kept_documents == []


def test_undo_names_the_documents_that_are_gone(chat: _Chat) -> None:
    changes = TurnChanges()
    row = chat.reply(changes)
    made = chat.report("agent text", turn=row)
    restored = chat.report("first agent text", turn=row)
    chat.write(restored, "user text")
    chat.write(restored, "second agent text", turn=row)
    for document_id in (made, restored):
        changes.note_document(document_id, "created")
    row.turn_changes = changes.to_record()
    chat.db.commit()

    undone = undo_turn(chat.db, chat.access, chat.session.id, row.id).undone

    assert undone.deleted_documents == [made]
    assert chat.text(restored) == "user text"


def test_undo_restores_edited_text_and_skips_a_deleted_document(chat: _Chat) -> None:
    edited = chat.report("pre-turn text")
    gone = chat.report("x")
    row = chat.reply(TurnChanges())
    chat.write(edited, "agent text", turn=row)
    chat.write(gone, "lost", turn=row)
    documents.delete(chat.db, chat.access, gone)

    undo_turn(chat.db, chat.access, chat.session.id, row.id)

    assert chat.text(edited) == "pre-turn text"


def test_undo_appends_the_earlier_text_as_a_new_version(chat: _Chat) -> None:
    edited = chat.report("pre-turn text")
    row = chat.reply(TurnChanges())
    chat.write(edited, "agent text", turn=row)

    undo_turn(chat.db, chat.access, chat.session.id, row.id)

    chat.db.expire_all()
    newest = store.versions_of(chat.db, edited)[0]
    assert (newest.number, newest.message_id) == (3, None)
    assert newest.author_id == chat.access.user.id
    assert newest.by_assistant is False


def test_undo_keeps_the_documents_saved_after_the_turn(chat: _Chat) -> None:
    edited = chat.report("pre-turn text")
    row = chat.reply(TurnChanges())
    chat.write(edited, "agent text", turn=row)
    made = chat.report("agent report", turn=row)
    # The user saves both documents after the turn settled.
    chat.write(edited, "user text")
    chat.write(made, "user text")

    undone = undo_turn(chat.db, chat.access, chat.session.id, row.id).undone

    assert set(undone.kept_documents) == {edited, made}
    assert [chat.text(edited), chat.text(made)] == ["user text"] * 2


def test_undo_keeps_the_documents_renamed_after_the_turn(chat: _Chat) -> None:
    edited = chat.report("pre-turn text")
    row = chat.reply(TurnChanges())
    chat.write(edited, "agent text", turn=row)
    made = chat.report("agent report", turn=row)
    for document_id, version in ((edited, 2), (made, 1)):
        documents.save(chat.db, chat.access, document_id, version=version, name="Mine")

    undone = undo_turn(chat.db, chat.access, chat.session.id, row.id).undone

    assert set(undone.kept_documents) == {edited, made}
    assert [chat.text(edited), chat.text(made)] == ["agent text", "agent report"]


def test_a_user_save_between_two_turn_saves_becomes_the_current_text(
    chat: _Chat,
) -> None:
    edited = chat.report("pre-turn text")
    row = chat.reply(TurnChanges())
    chat.write(edited, "first agent text", turn=row)
    chat.write(edited, "user text")
    chat.write(edited, "second agent text", turn=row)

    undone = undo_turn(chat.db, chat.access, chat.session.id, row.id).undone

    assert undone.kept_documents == []
    assert chat.text(edited) == "user text"


def test_undo_deletes_a_document_whose_every_version_is_the_turns(
    chat: _Chat,
) -> None:
    row = chat.reply(TurnChanges())
    made = chat.report("one", turn=row)
    chat.write(made, "two", turn=row)

    undo_turn(chat.db, chat.access, chat.session.id, row.id)

    chat.db.expire_all()
    assert chat.db.get(Document, made) is None
    assert not chat.db.scalars(
        select(DocumentVersion).where(DocumentVersion.document_id == made)
    ).all()


def test_a_second_undo_is_refused_and_changes_nothing(chat: _Chat) -> None:
    edited = chat.report("pre-turn text")
    row = chat.reply(TurnChanges())
    chat.write(edited, "agent text", turn=row)
    undo_turn(chat.db, chat.access, chat.session.id, row.id)

    with pytest.raises(ConflictError):
        undo_turn(chat.db, chat.access, chat.session.id, row.id)

    assert [v.number for v in store.versions_of(chat.db, edited)] == [3, 2, 1]


class _BoardTurn:
    """A network's Results board and a reply whose placed figures are noted."""

    SLOT = "balance-horizon"

    def __init__(self, db: Session) -> None:
        self.db = db
        record = add_example_project(db, admin_user(db))
        assert record.project is not None
        self.project = record.project
        self.path = record.path
        self.access = editor_access(record.project)
        self.session = add_session(db, admin_user(db), record.project)
        self.changes = TurnChanges()
        self.row = add_reply(db, add_prompt(db, self.session), self.changes)

    def definition(self, fold: int) -> ChartDefinition:
        found = resolve_figure(
            self.db, self.access, "results", self.path, self.SLOT, draw_hidden=True
        )
        return found.definition.model_copy(update={"fold": fold})

    def chart(self, fold: int, message_id: uuid.UUID | None = None) -> uuid.UUID:
        """Make a chart document no board shows."""
        return documents.create(
            self.db,
            self.access,
            "chart",
            "C",
            ChartBody(definition=self.definition(fold)),
            message_id=message_id,
            listed=False,
        ).id

    def point_at(self, document_id: uuid.UUID) -> RowChange:
        place = boards.address_of("results", self.path, self.SLOT)
        return boards.point_at(self.db, self.access, place, document_id)

    def place(self, fold: int) -> boards.PlacedEntry:
        """Add a figure as the reply."""
        item = PlaceDefinition(definition=self.definition(fold))
        return self._placed(item)

    def place_address(self, document_id: uuid.UUID) -> boards.PlacedEntry:
        return self._placed(PlaceAddress(address=f"chart:{document_id}"))

    def adjust(self, fold: int) -> uuid.UUID:
        """Give the slot a chart the reply made."""
        document_id = self.chart(fold, self.row.id)
        self.changes.note_document(document_id, "created")
        self._note(self.point_at(document_id))
        return document_id

    def _placed(self, item: PlaceItem) -> boards.PlacedEntry:
        [placed] = boards.place_charts(
            self.db, self.access, "results", self.path, [item], self.row.id
        )
        assert placed.row is not None
        assert placed.document_id is not None
        if placed.document is not None:
            self.changes.note_document(placed.document_id, placed.document)
        self._note(placed.row)
        return placed

    def _note(self, change: RowChange) -> None:
        self.changes.note_row(change)
        self.row.turn_changes = self.changes.to_record()
        self.db.commit()

    def undo(self) -> CardUndone:
        return undo_turn(self.db, self.access, self.session.id, self.row.id).undone

    def board(self) -> Board:
        return boards.board(self.db, self.access, "results", self.path)

    def rows(self) -> list[BoardEntry]:
        self.db.expire_all()
        return list(self.db.scalars(select(BoardEntry)))


@pytest.fixture
def turn(engine_db: Session) -> _BoardTurn:
    return _BoardTurn(engine_db)


def test_undo_takes_back_a_report_and_the_figures_the_turn_placed(
    turn: _BoardTurn,
) -> None:
    slugs = [f.slug for f in turn.board().figures]
    users = turn.chart(2)
    turn.point_at(users)
    turn.db.commit()
    adjusted = turn.adjust(5)
    report = documents.create(
        turn.db,
        turn.access,
        "report",
        "R",
        {"markdown": "agent"},
        message_id=turn.row.id,
    )
    appended = turn.place(7)

    turn.undo()

    turn.db.expire_all()
    for made in (report.id, adjusted, appended.document_id):
        assert turn.db.get(Document, made) is None
    assert [r.document_id for r in turn.rows()] == [users]
    assert [f.slug for f in turn.board().figures] == slugs
    shown = resolve_figure(turn.db, turn.access, "results", turn.path, turn.SLOT)
    assert shown.definition.model_dump()["fold"] == 2


@pytest.mark.parametrize("at_slot", [False, True])
def test_undo_removes_a_placed_figure_and_its_chart(
    turn: _BoardTurn, *, at_slot: bool
) -> None:
    before = turn.board()
    made = turn.adjust(7) if at_slot else turn.place(7).document_id

    undone = turn.undo()

    assert undone.deleted_documents == [made]
    assert undone.kept_documents == []
    assert turn.rows() == []
    assert turn.board().figures == before.figures


def test_undo_removes_a_row_placed_by_address_and_keeps_the_chart(
    turn: _BoardTurn,
) -> None:
    chart = turn.chart(7)
    before = turn.board()
    turn.place_address(chart)

    undone = turn.undo()

    assert undone.deleted_documents == []
    assert turn.rows() == []
    assert turn.db.get(Document, chart) is not None
    assert turn.board().figures == before.figures


def test_undo_leaves_a_drawn_and_placed_chart_in_its_message_unlisted(
    turn: _BoardTurn,
) -> None:
    chart = turn.chart(7, turn.row.id)
    shown = ChartPart(
        type="chart",
        project_id=turn.project.id,
        address=f"chart:{chart}@1",
        title="C",
    )
    turn.row.parts = AgentMessageParts(parts=[shown]).model_dump(mode="json")
    turn.place_address(chart)

    undone = turn.undo()

    turn.db.expire_all()
    assert turn.rows() == []
    assert undone.deleted_documents == []
    assert turn.db.get(Document, chart).listed is False
    drawn = resolve_chart(turn.db, turn.access, shown.address)
    assert drawn.definition.model_dump()["fold"] == 7


def _table_in(turn: _BoardTurn, row: AgentMessage) -> tuple[uuid.UUID, TablePart]:
    """A table the reply made, as `create_table` leaves it."""
    made = documents.create(
        turn.db,
        turn.access,
        "table",
        None,
        table_body(),
        message_id=row.id,
        listed=False,
    )
    part = TablePart(
        type="table",
        project_id=turn.project.id,
        address=f"table:{made.id}@1",
        title=made.name,
    )
    row.parts = AgentMessageParts(parts=[part]).model_dump(mode="json")
    turn.db.commit()
    return made.id, part


def test_undo_leaves_a_shown_table_off_the_list_for_its_card(
    turn: _BoardTurn,
) -> None:
    table, _ = _table_in(turn, turn.row)

    undone = turn.undo()

    turn.db.expire_all()
    assert turn.db.get(Document, table).listed is False
    assert undone.kept_documents == []
    assert undone.deleted_documents == []


def _earlier_reply(turn: _BoardTurn) -> AgentMessage:
    prompt = add_prompt(turn.db, turn.session)
    reply = add_reply(turn.db, prompt, None)
    prompt.created_at = turn.row.created_at - timedelta(minutes=2)
    reply.created_at = turn.row.created_at - timedelta(minutes=1)
    turn.db.commit()
    turn.db.expire_all()
    return reply


def _earlier_chart(turn: _BoardTurn) -> uuid.UUID:
    """A chart an earlier reply of the chat drew."""
    reply = _earlier_reply(turn)
    chart = turn.chart(7, reply.id)
    turn.db.get(DocumentVersion, (chart, 1)).created_at = reply.created_at
    turn.db.commit()
    return chart


def _use(turn: _BoardTurn, chart: uuid.UUID, used: str) -> None:
    """Let the reply place or cite the chart, which lists it."""
    if used == "placed":
        turn.place_address(chart)
    else:
        markdown = cite_directive(f"chart:{chart}", "c0")
        documents.create(
            turn.db,
            turn.access,
            "report",
            "R",
            {"markdown": markdown},
            message_id=turn.row.id,
        )
    turn.db.expire_all()
    assert turn.db.get(Document, chart).listed


@pytest.mark.parametrize("used", ["placed", "cited"])
@pytest.mark.parametrize("refined", [False, True])
def test_undo_unlists_an_earlier_chat_chart_the_turn_listed(
    turn: _BoardTurn, *, refined: bool, used: str
) -> None:
    chart = _earlier_chart(turn)
    if refined:
        body = ChartBody(definition=turn.definition(3))
        documents.save(
            turn.db, turn.access, chart, version=1, body=body, message_id=turn.row.id
        )
    _use(turn, chart, used)

    undone = turn.undo()

    turn.db.expire_all()
    assert undone.kept_documents == []
    assert not turn.db.get(Document, chart).listed
    documents.delete_unlisted_of_session(turn.db, turn.session.id)
    turn.db.commit()
    assert turn.db.scalar(select(Document.id).where(Document.id == chart)) is None


@pytest.mark.parametrize("since", ["before", "kept", "edited", "placed", "cited"])
def test_undo_leaves_an_earlier_chart_listed_that_others_listed_or_use(
    turn: _BoardTurn, since: str
) -> None:
    chart = _earlier_chart(turn)
    if since == "before":
        item = PlaceAddress(address=f"chart:{chart}")
        [mine] = boards.place_charts(
            turn.db, turn.access, "results", turn.path, [item], None
        )
        boards.remove_entry(turn.db, turn.access, "results", turn.path, mine.entry_id)
    _use(turn, chart, "cited" if since == "placed" else "placed")
    if since == "kept":
        documents.keep(turn.db, turn.access, chart)
    elif since == "edited":
        body = ChartBody(definition=turn.definition(3))
        documents.save(turn.db, turn.access, chart, version=1, body=body)
    elif since == "placed":
        turn.point_at(chart)
        turn.db.commit()
    elif since == "cited":
        markdown = cite_directive(f"chart:{chart}", "c0")
        documents.create(turn.db, turn.access, "report", "Mine", {"markdown": markdown})

    turn.undo()

    turn.db.expire_all()
    assert turn.db.get(Document, chart).listed


def test_undo_keeps_a_drawn_chart_the_user_kept_since(turn: _BoardTurn) -> None:
    chart = turn.chart(7, turn.row.id)
    turn.place_address(chart)
    documents.keep(turn.db, turn.access, chart)

    undone = turn.undo()

    assert turn.rows() == []
    assert undone.kept_documents == [chart]
    assert turn.db.get(Document, chart).listed


async def _adjust_by_tool(
    turn: _BoardTurn, address: str, fold: int, scope: str
) -> None:
    """Adjust through the assistant's tool, keeping what the turn keeps of it."""
    deps = deps_for(
        turn.db,
        user=admin_user(turn.db),
        project_row=turn.project,
        session=turn.session,
        turn_changes=turn.changes,
    )
    deps.message_id = turn.row.id
    result = await charts_tools.adjust_chart(
        run_context(deps),
        address,
        definition_payload(turn.definition(fold)),
        scope=scope,
    )
    assert "error" not in result, result
    part = ChartPart.model_validate(
        {"type": "chart", **{k: result[k] for k in ("project_id", "address", "title")}}
    )
    turn.row.parts = AgentMessageParts(parts=[part]).model_dump(mode="json")
    turn.row.turn_changes = turn.changes.to_record()
    turn.db.commit()


@pytest.mark.parametrize("only_here", [False, True])
async def test_undo_takes_back_an_assistant_adjustment(
    turn: _BoardTurn, *, only_here: bool
) -> None:
    item = PlaceDefinition(definition=turn.definition(7))
    [placed] = boards.place_charts(
        turn.db, turn.access, "results", turn.path, [item], None
    )
    chart = f"chart:{placed.document_id}"
    place = f"network:{turn.path}#results/{placed.entry_id}"
    report = documents.create(
        turn.db,
        turn.access,
        "report",
        "R",
        {"markdown": cite_directive(chart, "c0")},
    )
    shown = (place, f"{report.address}#charts/c0")

    def folds() -> list[int]:
        turn.db.expire_all()
        found = [resolve_chart(turn.db, turn.access, a) for a in shown]
        return [f.definition.model_dump()["fold"] for f in found]

    await _adjust_by_tool(turn, chart, 3, place if only_here else "everywhere")
    assert folds() == ([3, 7] if only_here else [3, 3])

    undone = turn.undo()

    assert folds() == [7, 7]
    assert [r.document_id for r in turn.rows()] == [placed.document_id]
    assert undone.kept_documents == []


@pytest.mark.parametrize("at_slot", [False, True])
def test_undo_leaves_a_figure_whose_chart_changed_since_on_the_board(
    turn: _BoardTurn, *, at_slot: bool
) -> None:
    if at_slot:
        chart, entry = turn.adjust(7), turn.SLOT
    else:
        placed = turn.place(7)
        chart, entry = placed.document_id, placed.entry_id
    body = ChartBody(definition=turn.definition(3))
    documents.save(turn.db, turn.access, chart, version=1, body=body.model_dump())

    undone = turn.undo()

    assert undone.kept_documents == [chart]
    shown = resolve_figure(turn.db, turn.access, "results", turn.path, entry)
    assert shown.definition.model_dump()["fold"] == 3


def test_undo_hides_a_slot_again_that_the_turn_filled(turn: _BoardTurn) -> None:
    boards.remove_entry(turn.db, turn.access, "results", turn.path, turn.SLOT)
    made = turn.adjust(7)

    turn.undo()

    assert turn.db.get(Document, made) is None
    assert turn.SLOT in [h.slug for h in turn.board().hidden]


def test_undo_keeps_a_chart_that_a_report_edited_after_the_turn_still_cites(
    turn: _BoardTurn,
) -> None:
    line = chart_directive(turn.definition(7), {"title": "T"})
    report = documents.create(
        turn.db,
        turn.access,
        "report",
        "R",
        {"markdown": line},
        message_id=turn.row.id,
    )
    [chart] = turn.db.scalars(select(Document.id).where(Document.kind == "chart"))
    assert isinstance(report.body, ReportBody)
    edited = f"{report.body.markdown}\n\nThe user's prose."
    documents.save(
        turn.db, turn.access, report.id, version=1, body={"markdown": edited}
    )

    undone = turn.undo()

    assert set(undone.kept_documents) == {report.id, chart}
    assert turn.db.get(Document, chart) is not None


def test_undo_keeps_a_chart_the_user_has_since_put_on_another_board(
    turn: _BoardTurn,
) -> None:
    placed = turn.place(7)
    elsewhere = BoardEntry(
        project_id=turn.project.id,
        scope_kind="compare",
        scope_id="another run",
        position=0,
        document_id=placed.document_id,
        origin="added",
    )
    turn.db.add(elsewhere)
    turn.db.commit()

    undone = turn.undo()

    assert undone.kept_documents == [placed.document_id]
    assert [r.id for r in turn.rows()] == [elsewhere.id]
    assert turn.db.get(Document, placed.document_id) is not None


def test_the_row_changes_survive_a_delete_that_lands_while_undo_takes_its_locks(
    turn: _BoardTurn, request: pytest.FixtureRequest
) -> None:
    placed = turn.place(7)
    report = documents.create(
        turn.db, turn.access, "report", "R", {"markdown": ""}, message_id=turn.row.id
    )

    landed: list[bool] = []

    def concurrent_delete(state: ORMExecuteState) -> None:
        # Another request deletes the report before undo takes its first lock.
        if landed or not state.is_update or state.bind_mapper.class_ is not Document:
            return
        landed.append(True)
        with new_session() as other:
            other.execute(delete(Document).where(Document.id == report.id))
            other.commit()

    event.listen(turn.db, "do_orm_execute", concurrent_delete)
    request.addfinalizer(
        lambda: event.remove(turn.db, "do_orm_execute", concurrent_delete)
    )

    turn.undo()

    assert turn.rows() == []
    assert turn.db.get(Document, placed.document_id) is None
    assert turn.db.get(Document, report.id) is None


def _repointed(turn: _BoardTurn, *, at_slot: bool = False) -> tuple[str, RowChange]:
    """A row showing one chart, as if a reply had repointed it from another."""
    if at_slot:
        entry_id, made = turn.SLOT, turn.point_at(turn.chart(7))
        turn.db.commit()
    else:
        [placed] = boards.place_charts(
            turn.db,
            turn.access,
            "results",
            turn.path,
            [PlaceDefinition(definition=turn.definition(7))],
            None,
        )
        assert placed.row is not None
        entry_id, made = placed.entry_id, placed.row
    change = RowChange(
        entry_id=made.entry_id, before=turn.chart(5), after=made.after, made=False
    )
    return entry_id, change


def test_undo_points_a_repointed_row_back_to_the_chart_it_showed(
    turn: _BoardTurn,
) -> None:
    _, change = _repointed(turn)

    documents.undo_message(turn.db, turn.access, turn.row.id, rows=[change])
    turn.db.commit()

    assert [r.document_id for r in turn.rows()] == [change.before]
    # Listed, so deleting the chat that drew it leaves the board its chart.
    assert turn.db.get(Document, change.before).listed


@pytest.mark.parametrize("gone", ["deleted", "already on the board"])
@pytest.mark.parametrize("at_slot", [False, True])
def test_undo_takes_a_chart_off_a_row_that_cannot_point_back(
    turn: _BoardTurn, *, at_slot: bool, gone: str
) -> None:
    entry_id, change = _repointed(turn, at_slot=at_slot)
    assert change.before is not None
    if gone == "deleted":
        documents.delete(turn.db, turn.access, change.before)
    else:
        turn.db.add(
            BoardEntry(
                project_id=turn.project.id,
                scope_kind="results",
                scope_id=turn.path,
                position=9,
                document_id=change.before,
                origin="added",
            )
        )
        turn.db.commit()

    documents.undo_message(turn.db, turn.access, turn.row.id, rows=[change])
    turn.db.commit()

    missing = [] if at_slot else [entry_id]
    assert turn.board().missing == missing
    assert [r.slug for r in turn.rows() if r.slug is not None] == []


def test_undo_leaves_a_row_that_has_moved_on_since(turn: _BoardTurn) -> None:
    _, change = _repointed(turn)
    stale = change.model_copy(update={"after": uuid.uuid4(), "made": True})

    documents.undo_message(turn.db, turn.access, turn.row.id, rows=[stale])
    turn.db.commit()

    assert [r.document_id for r in turn.rows()] == [change.after]


def test_undo_locks_every_chart_in_id_order_before_it_writes(
    turn: _BoardTurn,
) -> None:
    charts = [
        documents.create(
            turn.db,
            turn.access,
            "chart",
            "C",
            ChartBody(definition=turn.definition(fold)),
        )
        for fold in (5, 7)
    ]
    before, after = sorted(c.id for c in charts)
    document = store.lock(turn.db, after)
    body = ChartBody(definition=turn.definition(3))
    store.append(turn.db, document, body, author_id=None, message_id=turn.row.id)
    row = BoardEntry(
        project_id=turn.project.id,
        scope_kind="results",
        scope_id=turn.path,
        position=0,
        document_id=after,
        origin="added",
    )
    turn.db.add(row)
    turn.db.commit()
    change = RowChange(entry_id=row.id, before=before, after=after, made=False)
    steps: list[object] = []
    ids = {before.hex: before, after.hex: after}

    def capture(_conn, _cursor, statement: str, params, *_rest) -> None:
        if statement.startswith("UPDATE documents SET name=documents.name"):
            values = params.values() if isinstance(params, dict) else params
            steps.extend(
                ids[h] for v in values if (h := str(v).replace("-", "")) in ids
            )
        elif statement.startswith(("INSERT", "UPDATE", "DELETE")):
            steps.append("write")

    engine = turn.db.get_bind()
    event.listen(engine, "before_cursor_execute", capture)
    try:
        documents.undo_message(turn.db, turn.access, turn.row.id, rows=[change])
    finally:
        event.remove(engine, "before_cursor_execute", capture)

    assert steps[: steps.index("write")] == [before, after]
    assert before not in steps[steps.index("write") :]


@pytest.mark.parametrize("only_here", [False, True])
async def test_undo_takes_back_the_adjusted_label_of_a_figure(
    turn: _BoardTurn, *, only_here: bool
) -> None:
    item = PlaceDefinition(definition=turn.definition(2))
    [placed] = boards.place_charts(
        turn.db, turn.access, "results", turn.path, [item], None
    )
    place = f"network:{turn.path}#results/{placed.entry_id}"

    def origin() -> str:
        turn.db.expire_all()
        return resolve_figure(
            turn.db, turn.access, "results", turn.path, placed.entry_id
        ).origin

    await _adjust_by_tool(
        turn, f"chart:{placed.document_id}", 5, place if only_here else "everywhere"
    )
    assert origin() == "adjusted"

    turn.undo()

    assert origin() == "asked"


def test_undo_cancels_an_active_run_keeps_its_row_and_leaves_finished_work(
    chat: _Chat,
) -> None:
    running = chat.run(RunStatus.RUNNING)
    finished = chat.run(RunStatus.COMPLETED)
    running_id, finished_id = running.id, finished.id
    changes = TurnChanges()
    changes.note_run(running_id)
    changes.note_run(finished_id)
    changes.note_study("lock_scope")
    row = chat.reply(changes)

    undone = undo_turn(chat.db, chat.access, chat.session.id, row.id).undone

    assert undone.stopped_runs == [running_id]
    assert undone.kept_runs == [finished_id]
    assert undone.study_steps == ["lock_scope"]
    chat.db.expire_all()
    assert chat.db.get(Run, running_id).status == RunStatus.CANCELLED
    assert chat.db.get(Run, finished_id).status == RunStatus.COMPLETED


def _edited_workdir(
    chat: _Chat,
    tmp_path: Path,
    changes: TurnChanges | None = None,
    *,
    restorable: bool = True,
) -> tuple[Path, AgentMessage]:
    """A cloned workdir the agent edited, and the settled reply whose card holds it."""
    settings_override(mode="server", app={"projects_root": str(tmp_path / "projects")})
    project: Project = chat.project
    project.workflow_sha = "a" * 40
    chat.db.commit()
    wd = clone_seeded(
        project, tmp_path, {"config.yaml": "scenario: base\n", "notes.md": "mine\n"}
    )
    from_tree = snapshot_tree(project)
    (wd / "config.yaml").write_text("scenario: agent\n")
    (wd / "added.txt").write_text("new\n")
    to_tree = snapshot_tree(project)
    files = [
        ChangedFileEntry(
            path=f.path, status=f.status, additions=f.additions, deletions=f.deletions
        )
        for f in diff_summary(project, from_tree, to_tree)
    ]
    row = chat.reply(
        changes or TurnChanges(),
        trees=(from_tree, to_tree),
        files=files,
        restorable=restorable,
    )
    return wd, row


def test_undo_keeps_the_files_of_a_card_not_based_on_the_turns_start(
    chat: _Chat, tmp_path: Path
) -> None:
    wd, row = _edited_workdir(chat, tmp_path, restorable=False)

    undone = undo_turn(chat.db, chat.access, chat.session.id, row.id).undone

    # Its base may hold the user's earlier edits, so restoring it would revert them.
    assert (undone.restored_files, undone.kept_files) == (
        0,
        ["added.txt", "config.yaml"],
    )
    assert (wd / "config.yaml").read_text() == "scenario: agent\n"
    assert (wd / "added.txt").exists()


def test_only_a_card_diffed_from_the_turns_start_restores_files(
    chat: _Chat, tmp_path: Path
) -> None:
    project: Project = chat.project
    project.workflow_sha = "a" * 40
    chat.db.commit()
    wd = clone_seeded(project, tmp_path, {"config.yaml": "scenario: base\n"})
    project.workflow_sha = head_sha_at(wd)
    chat.db.commit()
    based = chat.reply(_own("config.yaml"))
    snapshot_turn_base(project.id, based.id)
    (wd / "config.yaml").write_text("scenario: agent\n")
    assert snapshot_turn(chat.db, chat.session.id, based.id).restorable
    based.active = False
    chat.db.commit()
    # A regenerated reply whose own start snapshot failed.
    unbased = chat.reply(_own("config.yaml"))
    (wd / "config.yaml").write_text("scenario: again\n")

    assert not snapshot_turn(chat.db, chat.session.id, unbased.id).restorable


def test_undo_keeps_a_file_the_user_edited_after_the_turn(
    chat: _Chat, tmp_path: Path
) -> None:
    wd, row = _edited_workdir(chat, tmp_path)
    (wd / "config.yaml").write_text("scenario: user\n")

    undone = undo_turn(chat.db, chat.access, chat.session.id, row.id).undone

    assert (undone.restored_files, undone.kept_files) == (1, ["config.yaml"])
    assert (wd / "config.yaml").read_text() == "scenario: user\n"
    assert not (wd / "added.txt").exists()


def test_undo_restores_the_changed_files_requests_a_publish_and_leaves_a_user_edit(
    chat: _Chat, tmp_path: Path
) -> None:
    wd, row = _edited_workdir(chat, tmp_path)
    (wd / "notes.md").write_text("user edit\n")

    undone = undo_turn(chat.db, chat.access, chat.session.id, row.id).undone

    assert undone.restored_files == 2
    assert (wd / "config.yaml").read_text() == "scenario: base\n"
    assert not (wd / "added.txt").exists()
    assert (wd / "notes.md").read_text() == "user edit\n"
    chat.db.expire_all()
    [request] = chat.db.scalars(select(StorePublishRequest)).all()
    assert (request.project_id, request.cause, request.message_id) == (
        chat.project.id,
        "write",
        row.id,
    )


def test_undo_with_a_held_run_and_changed_files_is_refused_untouched(
    chat: _Chat, tmp_path: Path
) -> None:
    edited_id = chat.report("pre-turn text")
    run_id = chat.run(RunStatus.RUNNING).id
    queue.enqueue(chat.db, "run", run_id, group_key=f"project:{chat.project.id}")
    chat.db.commit()
    with new_session() as claimer:
        assert claim_job(claimer, kinds=("run",), claimed_by=uuid.uuid4()) is not None
    changes = TurnChanges()
    changes.note_run(run_id)
    wd, row = _edited_workdir(chat, tmp_path, changes)
    row_id = row.id
    made_id = chat.report("fresh", turn=row)
    chat.write(edited_id, "agent text", turn=row)

    with pytest.raises(ConflictError) as refused:
        undo_turn(chat.db, chat.access, chat.session.id, row_id)

    # The client keeps the turn's undo for a retry on this code.
    assert refused.value.code == ErrorCode.RUN_IN_PROGRESS
    chat.db.expire_all()
    assert chat.db.get(Document, made_id) is not None
    assert chat.text(edited_id) == "agent text"
    assert (wd / "config.yaml").read_text() == "scenario: agent\n"
    assert (wd / "added.txt").exists()
    assert chat.db.get(AgentMessage, row_id).turn_changes.get("undone") is None
    assert queue.open_job(chat.db, "run", run_id).cancel_requested is True

    with new_session() as worker:
        settled = worker.get(Run, run_id)
        settled.status = RunStatus.CANCELLED
        worker.commit()

    undone = undo_turn(chat.db, chat.access, chat.session.id, row_id).undone

    assert undone.restored_files == 2
    # The refused attempt stopped the run, so the retry does not call it kept.
    assert (undone.stopped_runs, undone.kept_runs) == ([run_id], [])
    chat.db.expire_all()
    assert chat.db.get(Document, made_id) is None
    assert chat.text(edited_id) == "pre-turn text"
    assert (wd / "config.yaml").read_text() == "scenario: base\n"


def test_undo_of_a_reaped_turn_lists_its_edited_files_as_kept(chat: _Chat) -> None:
    changes = _own("config.yaml", "added.txt")
    changes.note_study("lock_scope")
    # A reaped turn settles its live card, which never diffed the files.
    row = chat.reply(changes, status=MessageStatus.INTERRUPTED)

    undone = undo_turn(chat.db, chat.access, chat.session.id, row.id).undone

    assert (undone.restored_files, undone.kept_files) == (
        0,
        ["added.txt", "config.yaml"],
    )


def test_undo_writes_undone_into_the_card_and_the_record(chat: _Chat) -> None:
    changes = TurnChanges()
    changes.note_study("lock_scope")
    row = chat.reply(changes)

    undo_turn(chat.db, chat.access, chat.session.id, row.id)

    chat.db.expire_all()
    stored = chat.db.get(AgentMessage, row.id)
    assert _card(stored).undone.study_steps == ["lock_scope"]
    assert stored.turn_changes["undone"]["study_steps"] == ["lock_scope"]
    assert TurnChanges.from_record(stored.turn_changes).study_steps == ["lock_scope"]
    with pytest.raises(ConflictError):
        undo_turn(chat.db, chat.access, chat.session.id, row.id)


def test_a_turn_that_is_not_the_last_reply_is_refused(chat: _Chat) -> None:
    changes = TurnChanges()
    changes.note_study("lock_scope")
    old = chat.reply(changes)
    chat.prompt = add_prompt(chat.db, chat.session)
    chat.reply(changes)

    with pytest.raises(ConflictError):
        undo_turn(chat.db, chat.access, chat.session.id, old.id)


def test_an_open_turn_and_a_turn_without_a_record_are_refused(chat: _Chat) -> None:
    changes = TurnChanges()
    changes.note_study("lock_scope")
    open_row = chat.reply(changes, status=MessageStatus.STREAMING)
    with pytest.raises(ConflictError) as running:
        undo_turn(chat.db, chat.access, chat.session.id, open_row.id)
    # The client keeps its undo mark for a turn that is still running.
    assert running.value.code == ErrorCode.TURN_RUNNING
    open_row.status = MessageStatus.COMPLETE
    open_row.turn_changes = None
    chat.db.commit()

    with pytest.raises(ConflictError):
        undo_turn(chat.db, chat.access, chat.session.id, open_row.id)


def test_undo_moves_the_turn_snapshot_back_to_its_base(
    chat: _Chat, tmp_path: Path
) -> None:
    _, row = _edited_workdir(chat, tmp_path)
    card = _card(row)
    row.tree_sha = card.to_tree
    chat.db.commit()

    undo_turn(chat.db, chat.access, chat.session.id, row.id)

    chat.db.expire_all()
    # The next turn bases its diff on this, so it must not hold the undone edits.
    assert chat.db.get(AgentMessage, row.id).tree_sha == card.from_tree


def test_a_turn_diffs_from_its_start_so_undo_keeps_earlier_edits(
    chat: _Chat, tmp_path: Path
) -> None:
    project: Project = chat.project
    project.workflow_sha = "a" * 40
    chat.db.commit()
    wd = clone_seeded(
        project, tmp_path, {"config.yaml": "scenario: base\n", "notes.md": "mine\n"}
    )
    # An edit from before the turn: the user's own, or an earlier session's.
    (wd / "notes.md").write_text("user edit\n")
    row = chat.reply(_own("config.yaml"))
    snapshot_turn_base(project.id, row.id)
    (wd / "config.yaml").write_text("scenario: agent\n")

    card = snapshot_turn(chat.db, chat.session.id, row.id)

    assert card is not None
    assert [f.path for f in card.files] == ["config.yaml"]
    assert restore_paths(project, card.from_tree, card.to_tree).restored == 1
    assert (wd / "notes.md").read_text() == "user edit\n"
    assert (wd / "config.yaml").read_text() == "scenario: base\n"


def _started(
    chat: _Chat, changes: TurnChanges, tmp_path: Path
) -> tuple[Path, AgentMessage]:
    """A cloned workdir and a reply whose start snapshot is taken."""
    project: Project = chat.project
    project.workflow_sha = "a" * 40
    chat.db.commit()
    wd = clone_seeded(
        project, tmp_path, {"config.yaml": "scenario: base\n", "notes.md": "mine\n"}
    )
    row = chat.reply(changes)
    snapshot_turn_base(project.id, row.id)
    return wd, row


def test_a_file_another_writer_changed_during_the_turn_is_not_the_turns(
    chat: _Chat, tmp_path: Path
) -> None:
    wd, row = _started(chat, _own("config.yaml"), tmp_path)
    (wd / "config.yaml").write_text("scenario: agent\n")
    # The user saves a file while the agent is thinking.
    (wd / "notes.md").write_text("user edit\n")

    card = snapshot_turn(chat.db, chat.session.id, row.id)

    assert card is not None
    assert [f.path for f in card.files] == ["config.yaml"]
    assert restore_paths(chat.project, card.from_tree, card.to_tree).restored == 1
    assert (wd / "notes.md").read_text() == "user edit\n"
    assert (wd / "config.yaml").read_text() == "scenario: base\n"


def test_a_turn_whose_tool_calls_went_untracked_lists_its_files_but_keeps_them(
    chat: _Chat, tmp_path: Path
) -> None:
    changes = _own("config.yaml")
    changes.note_untracked()
    wd, row = _started(chat, changes, tmp_path)
    (wd / "config.yaml").write_text("scenario: agent\n")
    (wd / "notes.md").write_text("user edit\n")

    card = snapshot_turn(chat.db, chat.session.id, row.id)

    assert card is not None
    assert [f.path for f in card.files] == ["config.yaml", "notes.md"]
    assert not card.restorable


def test_a_regenerated_reply_keeps_an_edit_made_between_the_attempts(
    chat: _Chat, tmp_path: Path
) -> None:
    project: Project = chat.project
    project.workflow_sha = "a" * 40
    chat.db.commit()
    wd = clone_seeded(
        project, tmp_path, {"config.yaml": "scenario: base\n", "notes.md": "mine\n"}
    )
    first = chat.reply(_own("config.yaml"))
    snapshot_turn_base(project.id, first.id)
    (wd / "config.yaml").write_text("scenario: first\n")
    snapshot_turn(chat.db, chat.session.id, first.id)
    first.active = False
    chat.db.commit()
    # The user's edit between the attempts is not the regenerated reply's.
    (wd / "notes.md").write_text("user edit\n")
    second = chat.reply(_own("added.txt"))
    snapshot_turn_base(project.id, second.id)
    (wd / "added.txt").write_text("new\n")

    card = snapshot_turn(chat.db, chat.session.id, second.id)

    assert card is not None
    assert [f.path for f in card.files] == ["added.txt", "config.yaml"]
    assert restore_paths(project, card.from_tree, card.to_tree).restored == 2
    assert (wd / "notes.md").read_text() == "user edit\n"
    assert (wd / "config.yaml").read_text() == "scenario: base\n"
    assert not (wd / "added.txt").exists()


def test_an_undo_that_another_undo_won_meanwhile_is_refused_untouched(
    chat: _Chat, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    # The run's cancel commits, which drops the first row lock: without it the
    # other session's write would wait on a lock its own caller holds.
    changes = TurnChanges()
    changes.note_run(chat.run(RunStatus.RUNNING).id)
    wd, row = _edited_workdir(chat, tmp_path, changes)
    row_id = row.id

    def concurrent_win(state: ORMExecuteState) -> None:
        # The other undo commits just before this one locks the row again.
        relock = (
            state.is_column_load
            and "FOR UPDATE" in str(state.statement)
            and any(m.class_ is AgentMessage for m in state.all_mappers)
        )
        if not relock:
            return
        with new_session() as other:
            won = other.get(AgentMessage, row_id)
            won.turn_changes = {**won.turn_changes, "undone": {}}
            other.commit()

    event.listen(chat.db, "do_orm_execute", concurrent_win)
    request.addfinalizer(
        lambda: event.remove(chat.db, "do_orm_execute", concurrent_win)
    )

    with pytest.raises(ConflictError):
        undo_turn(chat.db, chat.access, chat.session.id, row_id)

    assert (wd / "config.yaml").read_text() == "scenario: agent\n"
    assert (wd / "added.txt").exists()


def test_a_failed_file_restore_leaves_the_documents_and_the_turn_undoable(
    chat: _Chat, tmp_path: Path
) -> None:
    edited_id = chat.report("pre-turn text")
    _, row = _edited_workdir(chat, tmp_path)
    row_id = row.id
    made_id = chat.report("fresh", turn=row)
    chat.write(edited_id, "agent text", turn=row)
    # The base tree is gone from the object store, so the restore fails.
    envelope = AgentMessageParts.model_validate(row.parts)
    for part in envelope.parts:
        if isinstance(part, ChangeCardPart):
            part.from_tree = "0" * 40
    row.parts = envelope.model_dump(mode="json")
    chat.db.commit()

    with pytest.raises(UnprocessableError):
        undo_turn(chat.db, chat.access, chat.session.id, row_id)

    chat.db.rollback()
    chat.db.expire_all()
    assert chat.db.get(Document, made_id) is not None
    assert chat.text(edited_id) == "agent text"
    assert chat.db.get(AgentMessage, row_id).turn_changes.get("undone") is None


def test_the_card_trees_of_a_regenerated_reply_outlive_a_gc(
    chat: _Chat, tmp_path: Path
) -> None:
    project: Project = chat.project
    project.workflow_sha = "a" * 40
    chat.db.commit()
    wd = clone_seeded(
        project, tmp_path, {"config.yaml": "scenario: base\n", "notes.md": "mine\n"}
    )
    first = chat.reply(_own("config.yaml"))
    snapshot_turn_base(project.id, first.id)
    (wd / "config.yaml").write_text("scenario: first\n")
    snapshot_turn(chat.db, chat.session.id, first.id)
    first.active = False
    chat.db.commit()
    (wd / "notes.md").write_text("user edit\n")
    second = chat.reply(_own("added.txt"))
    snapshot_turn_base(project.id, second.id)
    (wd / "added.txt").write_text("new\n")
    card = snapshot_turn(chat.db, chat.session.id, second.id)
    assert card is not None

    # Both trees are grafts no snapshot wrote, so only their anchors keep them.
    subprocess.run(
        ["git", "-c", "gc.reflogExpireUnreachable=now", "gc", "--prune=now", "-q"],
        cwd=wd,
        check=True,
    )

    assert restore_paths(project, card.from_tree, card.to_tree).restored == 2
    assert (wd / "config.yaml").read_text() == "scenario: base\n"
