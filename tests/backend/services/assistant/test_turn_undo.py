"""Undoing the last turn, so its documents, runs and workflow files go back."""

from __future__ import annotations

import os
import subprocess
import threading
import time
import uuid
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import delete, event, select

from pypsa_app.backend.agent import charts_tools
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import (
    ConflictError,
    ErrorCode,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.jobs.queue import claim_job
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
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
    finalize_row,
    paths_since,
    tip_tree,
)
from pypsa_app.backend.services.assistant.turn_undo import undo_turn
from pypsa_app.backend.services.boards.service import resolve_figure
from pypsa_app.backend.services.documents import service as documents
from pypsa_app.backend.services.documents import store
from pypsa_app.backend.services.pointers import resolve_chart
from pypsa_app.backend.services.projects.history import commit_pending
from pypsa_app.backend.services.projects.locks import ToolCallRunningError
from pypsa_app.backend.services.projects.workdir import upload_workdir_file
from pypsa_app.backend.services.study.leftovers import revert_leftovers
from pypsa_app.backend.workdir.paths import NO_GIT_DETAIL, rebuild_marker
from tests.support.agent import deps_for, run_context
from tests.support.agent_monitors import add_run, add_session
from tests.support.documents import table_body
from tests.support.git import clone_seeded, git
from tests.support.networks import add_example_project
from tests.support.settings import settings_override
from tests.support.skipped_sleeps import skip_sleeps
from tests.support.study import study_for
from tests.support.tool_calls import running_tool_call
from tests.support.turns import add_prompt, add_reply, commit_turn, own_paths
from tests.support.users import add_project, admin_user, editor_access

if TYPE_CHECKING:
    from collections.abc import Callable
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
        status: MessageStatus = MessageStatus.COMPLETE,
    ) -> AgentMessage:
        return add_reply(self.db, self.prompt, changes, status=status)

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


def _table_in(turn: _BoardTurn, row: AgentMessage) -> uuid.UUID:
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
    return made.id


def test_undo_leaves_a_shown_table_off_the_list_for_its_card(
    turn: _BoardTurn,
) -> None:
    table = _table_in(turn, turn.row)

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
    chat: _Chat, tmp_path: Path, changes: TurnChanges | None = None
) -> tuple[Path, AgentMessage]:
    """A cloned workdir the agent edited, and its settled, committed reply."""
    settings_override(mode="server", app={"projects_root": str(tmp_path / "projects")})
    wd = _cloned(chat, tmp_path)
    changes = changes or TurnChanges()
    changes.note_paths(["config.yaml", "added.txt"])
    row = _streaming(chat, changes)
    (wd / "config.yaml").write_text("scenario: agent\n")
    (wd / "added.txt").write_text("new\n")
    _finish(chat, row)
    return wd, row


def test_undo_keeps_the_files_of_a_card_not_based_on_the_turns_start(
    chat: _Chat, tmp_path: Path
) -> None:
    changes = TurnChanges()
    changes.note_untracked()
    wd, row = _edited_workdir(chat, tmp_path, changes)

    undone = undo_turn(chat.db, chat.access, chat.session.id, row.id).undone

    # Its base may hold the user's earlier edits, so restoring it would revert them.
    assert (undone.restored_files, undone.kept_files) == (
        0,
        ["added.txt", "config.yaml"],
    )
    assert (wd / "config.yaml").read_text() == "scenario: agent\n"
    assert (wd / "added.txt").exists()


def test_undo_keeps_a_file_the_user_edited_after_the_turn(
    chat: _Chat, tmp_path: Path
) -> None:
    wd, row = _edited_workdir(chat, tmp_path)
    (wd / "config.yaml").write_text("scenario: user\n")

    undone = undo_turn(chat.db, chat.access, chat.session.id, row.id).undone

    assert (undone.restored_files, undone.kept_files) == (1, ["config.yaml"])
    assert (wd / "config.yaml").read_text() == "scenario: user\n"
    # The revert holds the restored path alone, the user's edit stays pending.
    assert _git(wd, "diff", "--name-only", "HEAD^", "HEAD") == "added.txt"
    assert _git(wd, "status", "--porcelain").split() == ["M", "config.yaml"]
    assert not (wd / "added.txt").exists()


def test_undo_restores_the_changed_files_requests_a_publish_and_leaves_a_user_edit(
    chat: _Chat, tmp_path: Path
) -> None:
    wd, row = _edited_workdir(chat, tmp_path)
    (wd / "notes.md").write_text("user edit\n")
    chat.db.execute(delete(StorePublishRequest))
    chat.db.commit()

    undone = undo_turn(chat.db, chat.access, chat.session.id, row.id).undone

    assert undone.restored_files == 2
    assert (wd / "config.yaml").read_text() == "scenario: base\n"
    assert not (wd / "added.txt").exists()
    assert (wd / "notes.md").read_text() == "user edit\n"
    chat.db.expire_all()
    [request] = chat.db.scalars(select(StorePublishRequest)).all()
    assert (request.project_id, request.cause) == (chat.project.id, "write")


@pytest.mark.parametrize("missing", ["config.yaml", ".git"])
def test_undo_on_a_half_rebuilt_workdir_is_refused_untouched(
    chat: _Chat, tmp_path: Path, missing: str
) -> None:
    wd, row = _edited_workdir(chat, tmp_path)
    chat.project.snapshot_version = 1
    chat.db.commit()
    rebuild_marker(wd).parent.mkdir(parents=True, exist_ok=True)
    rebuild_marker(wd).touch()
    (wd / missing).rename(tmp_path / "missing")

    with pytest.raises(UnavailableError, match="not restored yet"):
        undo_turn(chat.db, chat.access, chat.session.id, row.id)

    chat.db.rollback()
    (tmp_path / "missing").rename(wd / missing)
    rebuild_marker(wd).unlink()
    undone = undo_turn(chat.db, chat.access, chat.session.id, row.id).undone
    assert (undone.restored_files, undone.kept_files) == (2, [])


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

    head = _git(wd, "rev-parse", "HEAD")
    with pytest.raises(ConflictError) as refused:
        undo_turn(chat.db, chat.access, chat.session.id, row_id)

    assert _git(wd, "rev-parse", "HEAD") == head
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


def test_undo_during_a_tool_call_is_refused_untouched_and_passes_after(
    chat: _Chat, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    skip_sleeps(monkeypatch)
    wd, row = _edited_workdir(chat, tmp_path)
    row_id = row.id
    made_id = chat.report("fresh", turn=row)
    chat.db.execute(delete(StorePublishRequest))
    chat.db.commit()
    head = _git(wd, "rev-parse", "HEAD")

    with (
        running_tool_call(chat.project.id),
        pytest.raises(ToolCallRunningError, match="running a command"),
    ):
        undo_turn(chat.db, chat.access, chat.session.id, row_id)

    chat.db.rollback()
    assert _git(wd, "rev-parse", "HEAD") == head
    assert (wd / "config.yaml").read_text() == "scenario: agent\n"
    assert (wd / "added.txt").exists()
    assert chat.db.get(Document, made_id) is not None
    assert chat.db.scalars(select(StorePublishRequest)).all() == []
    assert chat.db.get(AgentMessage, row_id).turn_changes.get("undone") is None

    undone = undo_turn(chat.db, chat.access, chat.session.id, row_id).undone

    assert undone.restored_files == 2


def _start_run(project_id: uuid.UUID) -> None:
    """Insert a queued run as another request does, without the workdir lock."""
    with new_session() as other:
        project = other.get(Project, project_id)
        add_run(other, project=project, status=RunStatus.QUEUED, exit_code=None)


def _start_turn(session_id: uuid.UUID) -> None:
    with new_session() as other:
        prompt = add_prompt(other, other.get(AgentSession, session_id))
        add_reply(other, prompt, TurnChanges(), status=MessageStatus.STREAMING)


def _at_commit(
    db: Session, number: int, then: Callable[[], None], *, before: bool = False
) -> None:
    """Call ``then`` around the ``number``th commit ``db`` makes from here on."""
    seen: list[None] = []

    def on_commit(_db: Session) -> None:
        seen.append(None)
        if len(seen) == number:
            then()

    event.listen(db, "before_commit" if before else "after_commit", on_commit)


# An undo that restores files commits ahead of the workdir lock, then its publish
# request, then itself.
_AHEAD_OF_THE_LOCK, _PUBLISH_REQUEST, _UNDO = 1, 2, 3


@pytest.mark.parametrize(
    ("meanwhile", "refusal"),
    [("run", "workdir edits are refused"), ("turn", "Only the last reply")],
)
def test_undo_is_refused_for_what_started_while_it_waited_for_the_workdir(
    chat: _Chat, tmp_path: Path, meanwhile: str, refusal: str
) -> None:
    wd, row = _edited_workdir(chat, tmp_path)
    row_id = row.id
    made_id = chat.report("fresh", turn=row)
    project_id, session_id = chat.project.id, chat.session.id
    chat.db.execute(delete(StorePublishRequest))
    chat.db.commit()
    head = _git(wd, "rev-parse", "HEAD")
    start = {
        "run": lambda: _start_run(project_id),
        "turn": lambda: _start_turn(session_id),
    }[meanwhile]
    _at_commit(chat.db, _AHEAD_OF_THE_LOCK, start)

    with pytest.raises(ConflictError, match=refusal):
        undo_turn(chat.db, chat.access, session_id, row_id)

    chat.db.rollback()
    assert _git(wd, "rev-parse", "HEAD") == head
    assert (wd / "config.yaml").read_text() == "scenario: agent\n"
    assert (wd / "added.txt").exists()
    assert chat.db.get(Document, made_id) is not None
    assert chat.db.scalars(select(StorePublishRequest)).all() == []
    assert chat.db.get(AgentMessage, row_id).turn_changes.get("undone") is None


def test_undo_is_refused_for_a_run_that_starts_after_its_publish_request(
    chat: _Chat, tmp_path: Path
) -> None:
    wd, row = _edited_workdir(chat, tmp_path)
    row_id = row.id
    made_id = chat.report("fresh", turn=row)
    project_id = chat.project.id
    head = _git(wd, "rev-parse", "HEAD")
    _at_commit(chat.db, _PUBLISH_REQUEST, lambda: _start_run(project_id))

    with pytest.raises(ConflictError, match="workdir edits are refused"):
        undo_turn(chat.db, chat.access, chat.session.id, row_id)

    assert _git(wd, "rev-parse", "HEAD") == head
    assert (wd / "config.yaml").read_text() == "scenario: agent\n"
    assert (wd / "added.txt").exists()
    assert chat.db.get(Document, made_id) is not None
    assert chat.db.get(AgentMessage, row_id).turn_changes.get("undone") is None


def test_a_run_dispatched_while_undo_restores_waits_for_it(
    chat: _Chat, tmp_path: Path
) -> None:
    _wd, row = _edited_workdir(chat, tmp_path)
    dispatch = threading.Thread(target=_start_run, args=(chat.project.id,))
    waited: list[bool] = []

    def start() -> None:
        dispatch.start()
        dispatch.join(timeout=0.3)
        waited.append(dispatch.is_alive())

    _at_commit(chat.db, _UNDO, start, before=True)

    undo_turn(chat.db, chat.access, chat.session.id, row.id)
    dispatch.join()

    assert waited == [True]


def test_undo_of_a_reaped_turn_lists_its_edited_files_as_kept(chat: _Chat) -> None:
    changes = own_paths("config.yaml", "added.txt")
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


def _finish(chat: _Chat, row: AgentMessage) -> ChangeCardPart:
    """Commit and settle the streaming reply as a turn's end does, return its card."""
    commit_turn(chat.db, chat.project.id, row)
    return _card(row)


def _cloned(chat: _Chat, tmp_path: Path) -> Path:
    project: Project = chat.project
    project.workflow_sha = "a" * 40
    chat.db.commit()
    return clone_seeded(
        project, tmp_path, {"config.yaml": "scenario: base\n", "notes.md": "mine\n"}
    )


def _streaming(chat: _Chat, changes: TurnChanges) -> AgentMessage:
    """A reply whose turn starts now, what is pending committed first."""
    commit_pending(chat.project.id, user_id=None)
    return chat.reply(changes, status=MessageStatus.STREAMING)


def test_a_turns_card_leaves_out_edits_from_before_it(
    chat: _Chat, tmp_path: Path
) -> None:
    wd = _cloned(chat, tmp_path)
    # The user's own, or an earlier session's.
    (wd / "notes.md").write_text("user edit\n")
    row = _streaming(chat, own_paths("config.yaml"))
    (wd / "config.yaml").write_text("scenario: agent\n")

    card = _finish(chat, row)

    assert [f.path for f in card.files] == ["config.yaml"]
    undone = undo_turn(chat.db, chat.access, chat.session.id, row.id).undone
    assert undone.restored_files == 1
    assert (wd / "notes.md").read_text() == "user edit\n"
    assert (wd / "config.yaml").read_text() == "scenario: base\n"


def test_undo_commits_a_restored_file_that_an_ignore_rule_covers(
    chat: _Chat, tmp_path: Path
) -> None:
    wd = _cloned(chat, tmp_path)
    (wd / ".gitignore").write_text("*.md\n")
    row = _streaming(chat, own_paths("notes.md"))
    (wd / "notes.md").unlink()
    _finish(chat, row)
    assert "notes.md" not in git("ls-tree", "--name-only", "HEAD", cwd=wd).split()

    undo_turn(chat.db, chat.access, chat.session.id, row.id)

    assert git("show", "HEAD:notes.md", cwd=wd) == "mine"
    assert (wd / "notes.md").read_text() == "mine\n"


@pytest.mark.parametrize("regenerated", [False, True], ids=["once", "regenerated"])
def test_undo_brings_back_a_reverted_leftover_edit_and_lists_it_again(
    chat: _Chat, tmp_path: Path, *, regenerated: bool
) -> None:
    wd = _cloned(chat, tmp_path)
    chat.project.workflow_sha = git("rev-parse", "HEAD", cwd=wd)
    study = study_for(chat.db, chat.session)
    study.leftover_edits = ["config.yaml"]
    chat.db.commit()
    (wd / "config.yaml").write_text("scenario: leftover\n")
    changes = TurnChanges()
    changes.note_leftovers({"config.yaml"})
    row = _streaming(chat, changes)
    revert_leftovers(
        chat.db, chat.access, chat.session, ["config.yaml"], turn_id=row.id
    )
    assert (wd / "config.yaml").read_text() == "scenario: base\n"

    card = _finish(chat, row)
    if regenerated:
        row = _regenerate(chat, wd, row)
    undo_turn(chat.db, chat.access, chat.session.id, row.id)

    assert [f.path for f in card.files] == ["config.yaml"]
    assert (wd / "config.yaml").read_text() == "scenario: leftover\n"
    chat.db.refresh(study)
    assert study.leftover_edits == ["config.yaml"]


def test_a_file_another_writer_changed_during_the_turn_is_not_the_turns(
    chat: _Chat, tmp_path: Path
) -> None:
    wd = _cloned(chat, tmp_path)
    row = _streaming(chat, own_paths("config.yaml"))
    (wd / "config.yaml").write_text("scenario: agent\n")
    # The user saves a file while the agent is thinking.
    (wd / "notes.md").write_text("user edit\n")

    card = _finish(chat, row)

    assert [f.path for f in card.files] == ["config.yaml"]
    undone = undo_turn(chat.db, chat.access, chat.session.id, row.id).undone
    assert undone.restored_files == 1
    assert (wd / "notes.md").read_text() == "user edit\n"


def test_undo_keeps_an_upload_over_a_file_the_turn_had_already_changed(
    chat: _Chat, tmp_path: Path
) -> None:
    wd = _cloned(chat, tmp_path)
    row = _streaming(chat, own_paths("config.yaml"))
    (wd / "config.yaml").write_text("scenario: agent\n")
    # As a run dispatch does in the middle of the turn.
    commit_pending(chat.project.id, user_id=None, turn_id=row.id)
    upload_workdir_file(chat.db, chat.access, "config.yaml", [b"scenario: user\n"])

    _finish(chat, row)

    undone = undo_turn(chat.db, chat.access, chat.session.id, row.id).undone
    assert undone.kept_files == ["config.yaml"]
    assert (wd / "config.yaml").read_text() == "scenario: user\n"


def test_undo_keeps_an_upload_made_during_a_tool_call(
    chat: _Chat, tmp_path: Path
) -> None:
    wd = _cloned(chat, tmp_path)
    changes = TurnChanges()
    row = _streaming(chat, changes)
    before = tip_tree(chat.project.id)
    (wd / "config.yaml").write_text("scenario: agent\n")
    for name in ("notes.md", "both.md"):
        upload_workdir_file(chat.db, chat.access, name, [b"user\n"])
    # The call edits one of the uploads after the user made it.
    (wd / "both.md").unlink()
    (wd / "both.md").write_text("agent\n")
    later = time.time() + 60
    os.utime(wd / "both.md", (later, later))

    changes.note_paths(paths_since(chat.project.id, before, row.id))

    assert set(changes.paths) == {"config.yaml", "both.md"}
    row.turn_changes = changes.to_record()
    chat.db.commit()
    _finish(chat, row)
    undo_turn(chat.db, chat.access, chat.session.id, row.id)
    assert (wd / "notes.md").read_text() == "user\n"
    assert (wd / "config.yaml").read_text() == "scenario: base\n"


def test_a_turn_whose_tool_calls_went_untracked_lists_its_files_but_keeps_them(
    chat: _Chat, tmp_path: Path
) -> None:
    wd = _cloned(chat, tmp_path)
    changes = own_paths("config.yaml")
    changes.note_untracked()
    row = _streaming(chat, changes)
    (wd / "config.yaml").write_text("scenario: agent\n")
    (wd / "notes.md").write_text("unseen\n")

    card = _finish(chat, row)

    assert [f.path for f in card.files] == ["config.yaml", "notes.md"]
    assert not card.restorable


def test_a_regenerated_reply_keeps_an_edit_made_between_the_attempts(
    chat: _Chat, tmp_path: Path
) -> None:
    wd = _cloned(chat, tmp_path)
    first = _streaming(chat, own_paths("config.yaml"))
    (wd / "config.yaml").write_text("scenario: first\n")
    _finish(chat, first)
    first.active = False
    chat.db.commit()
    # The user's edit between the attempts is not the regenerated reply's.
    (wd / "notes.md").write_text("user edit\n")
    second = _streaming(chat, own_paths("added.txt"))
    (wd / "added.txt").write_text("new\n")

    card = _finish(chat, second)

    # The replaced attempt's edit stays on disk, so the new card holds it too.
    assert [f.path for f in card.files] == ["added.txt", "config.yaml"]
    undone = undo_turn(chat.db, chat.access, chat.session.id, second.id).undone
    assert undone.restored_files == 2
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


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory modes")
def test_a_failed_file_restore_leaves_the_documents_and_the_turn_undoable(
    chat: _Chat, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    edited_id = chat.report("pre-turn text")
    wd, row = _edited_workdir(chat, tmp_path)
    row_id = row.id
    made_id = chat.report("fresh", turn=row)
    chat.write(edited_id, "agent text", turn=row)
    # The folder takes no new file, so the restore cannot write.
    wd.chmod(0o555)
    request.addfinalizer(lambda: wd.chmod(0o755))

    with pytest.raises(UnprocessableError):
        undo_turn(chat.db, chat.access, chat.session.id, row_id)

    chat.db.rollback()
    chat.db.expire_all()
    assert chat.db.get(Document, made_id) is not None
    assert chat.text(edited_id) == "agent text"
    assert chat.db.get(AgentMessage, row_id).turn_changes.get("undone") is None


def test_undo_restores_a_regenerated_reply_after_a_gc(
    chat: _Chat, tmp_path: Path
) -> None:
    wd = _cloned(chat, tmp_path)
    first = _streaming(chat, own_paths("config.yaml"))
    (wd / "config.yaml").write_text("scenario: first\n")
    _finish(chat, first)
    first.active = False
    chat.db.commit()
    (wd / "notes.md").write_text("user edit\n")
    second = _streaming(chat, own_paths("added.txt"))
    (wd / "added.txt").write_text("new\n")
    _finish(chat, second)

    # No ref holds a restore's trees, so they have to come from the commits.
    subprocess.run(
        ["git", "-c", "gc.reflogExpireUnreachable=now", "gc", "--prune=now", "-q"],
        cwd=wd,
        check=True,
    )
    undone = undo_turn(chat.db, chat.access, chat.session.id, second.id).undone

    assert undone.restored_files == 2
    assert (wd / "config.yaml").read_text() == "scenario: base\n"
    assert (wd / "notes.md").read_text() == "user edit\n"


def _git(wd: Path, *args: str) -> str:
    return git("-c", "core.quotePath=false", *args, cwd=wd)


def test_undo_adds_one_commit_reverting_the_turns_paths(
    chat: _Chat, tmp_path: Path
) -> None:
    wd, row = _edited_workdir(chat, tmp_path)
    turn = _git(wd, "rev-parse", "HEAD")
    # Someone else's later change to another path stays pending.
    (wd / "notes.md").write_text("user edit\n")

    undo_turn(chat.db, chat.access, chat.session.id, row.id)

    assert _git(wd, "rev-parse", "HEAD^") == turn
    assert _git(wd, "diff", "--name-only", "HEAD", f"{turn}^") == ""
    assert _git(wd, "status", "--porcelain").split() == ["M", "notes.md"]
    by = chat.access.user.username
    assert _git(wd, "log", "-1", "--format=%an|%s") == f'{by}|Undo "Edit 2 files"'
    assert _git(wd, "log", "-1", "--format=%b").strip() == (
        f"This reverts commit {turn}.\n\nUndoes: {row.id}"
    )


def test_an_undo_whose_commit_failed_reverts_the_turn_on_a_retry(
    chat: _Chat, tmp_path: Path
) -> None:
    wd, row = _edited_workdir(chat, tmp_path)
    row_id = row.id
    turn = _git(wd, "rev-parse", "HEAD")
    lock = wd / ".git" / "HEAD.lock"
    lock.touch(exist_ok=False)
    with pytest.raises(UnprocessableError, match="lock"):
        undo_turn(chat.db, chat.access, chat.session.id, row_id)
    chat.db.rollback()
    lock.unlink()
    assert (wd / "config.yaml").read_text() == "scenario: base\n"

    undone = undo_turn(chat.db, chat.access, chat.session.id, row_id).undone

    assert (undone.restored_files, undone.kept_files) == (2, [])
    assert _git(wd, "rev-parse", "HEAD^") == turn
    assert _git(wd, "diff", "--name-only", "HEAD", f"{turn}^") == ""


def _regenerate(chat: _Chat, wd: Path, replaced: AgentMessage) -> AgentMessage:
    """A committed reply to the same prompt that edits notes.md alone."""
    replaced.active = False
    chat.db.commit()
    row = _streaming(chat, own_paths("notes.md"))
    (wd / "notes.md").write_text("again\n")
    _finish(chat, row)
    return row


@pytest.mark.parametrize("kept", [False, True], ids=["reverted", "no-commit"])
def test_a_reply_regenerated_after_an_undo_lists_its_own_files_alone(
    chat: _Chat, tmp_path: Path, *, kept: bool
) -> None:
    wd, first = _edited_workdir(chat, tmp_path)
    if kept:
        # Changed since the turn, so the undo keeps both and makes no commit.
        (wd / "config.yaml").write_text("scenario: user\n")
        (wd / "added.txt").write_text("user\n")
    undone = undo_turn(chat.db, chat.access, chat.session.id, first.id).undone
    assert len(undone.kept_files) == (2 if kept else 0)

    second = _regenerate(chat, wd, first)

    assert [f.path for f in _card(second).files] == ["notes.md"]


def test_an_undo_without_a_commit_still_covers_every_attempt(
    chat: _Chat, tmp_path: Path
) -> None:
    wd, first = _edited_workdir(chat, tmp_path)
    second = _regenerate(chat, wd, first)
    for name in ("config.yaml", "added.txt", "notes.md"):
        (wd / name).write_text("user\n")
    undo_turn(chat.db, chat.access, chat.session.id, second.id)

    second.active = False
    chat.db.commit()
    third = _streaming(chat, own_paths("late.txt"))
    (wd / "late.txt").write_text("late\n")

    assert [f.path for f in _finish(chat, third).files] == ["late.txt"]


def test_a_change_to_a_restored_file_is_not_the_undone_turns(
    chat: _Chat, tmp_path: Path
) -> None:
    wd, row = _edited_workdir(chat, tmp_path)
    # Its end commit failed, after one from before a run.
    row.turn_changes = {**row.turn_changes, "committed": False}
    chat.db.commit()
    undo_turn(chat.db, chat.access, chat.session.id, row.id)

    (wd / "config.yaml").write_text("scenario: upload\n")
    commit_pending(chat.project.id, user_id=chat.session.user_id)

    assert _git(wd, "log", "-1", "--format=%an") == chat.session.owner.username


def test_undo_reverts_a_turns_commit_from_before_a_run_and_the_one_at_its_end(
    chat: _Chat, tmp_path: Path
) -> None:
    wd = _cloned(chat, tmp_path)
    row = _streaming(chat, own_paths("config.yaml", "added.txt"))
    pin = _git(wd, "rev-parse", "HEAD")
    (wd / "config.yaml").write_text("scenario: agent\n")
    # What a dispatch inside the turn does.
    commit_pending(chat.project.id, user_id=None, turn_id=row.id)
    mid = _git(wd, "rev-parse", "HEAD")
    run = chat.run(RunStatus.COMPLETED)
    run.git_sha = mid
    chat.db.commit()
    (wd / "added.txt").write_text("new\n")
    _finish(chat, row)
    end = _git(wd, "rev-parse", "HEAD")

    undone = undo_turn(chat.db, chat.access, chat.session.id, row.id).undone

    assert undone.restored_files == 2
    assert _git(wd, "diff", "--name-only", pin, "HEAD") == ""
    assert _git(wd, "log", "-1", "--format=%b").strip().splitlines() == [
        f"This reverts commit {mid}.",
        f"This reverts commit {end}.",
        "",
        f"Undoes: {row.id}",
    ]
    chat.db.expire_all()
    assert chat.db.get(Run, run.id).git_sha == mid
    refs = _git(wd, "for-each-ref", "--format=%(refname)")
    assert "refs/pypsa-app/turn" not in refs


def test_undo_lists_an_edit_that_no_commit_took_as_kept(
    chat: _Chat, tmp_path: Path
) -> None:
    wd = _cloned(chat, tmp_path)
    row = _streaming(chat, own_paths("config.yaml", "late.txt", "gone.txt"))
    (wd / "config.yaml").write_text("scenario: agent\n")
    # What a dispatch inside the turn does, the commit at its end fails.
    commit_pending(chat.project.id, user_id=None, turn_id=row.id)
    (wd / "late.txt").write_text("new\n")
    chat.db.refresh(row)
    parts = AgentMessageParts.model_validate(row.parts).parts
    finalize_row(chat.db, row, MessageStatus.COMPLETE, parts, None)
    chat.db.commit()

    undone = undo_turn(chat.db, chat.access, chat.session.id, row.id).undone

    assert (undone.restored_files, undone.kept_files) == (1, ["late.txt"])
    assert (wd / "late.txt").read_text() == "new\n"


def test_undo_of_a_regenerated_reply_reverts_both_attempts(
    chat: _Chat, tmp_path: Path
) -> None:
    wd, first = _edited_workdir(chat, tmp_path)
    second = _regenerate(chat, wd, first)

    undo_turn(chat.db, chat.access, chat.session.id, second.id)

    assert _git(wd, "diff", "--name-only", "origin/main", "HEAD") == ""
    assert _git(wd, "log", "-1", "--format=%(trailers:only)").strip().splitlines() == [
        f"Undoes: {first.id}",
        f"Undoes: {second.id}",
    ]


def test_undo_in_a_folder_without_git_is_refused(chat: _Chat, tmp_path: Path) -> None:
    chat.project.path = str(tmp_path)
    chat.db.commit()
    row = chat.reply(TurnChanges())

    with pytest.raises(ConflictError) as refused:
        undo_turn(chat.db, chat.access, chat.session.id, row.id)

    assert refused.value.detail == NO_GIT_DETAIL
