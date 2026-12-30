"""`TurnSink`: the part fold, the live frames before the commit, the session
frames after it, and the terminal writes."""

from __future__ import annotations

import asyncio
import contextlib
import threading
import uuid
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from pydantic_ai.messages import ModelMessage, RetryPromptPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from sqlalchemy import event, select

from pypsa_app.backend.agent import turn_job
from pypsa_app.backend.agent.effects import Effects
from pypsa_app.backend.agent.events import note_changes
from pypsa_app.backend.database import get_engine, new_session
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.jobs.inloop import JobSignals
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    Job,
    MessageStatus,
    Project,
    ProjectRole,
    StorePublishRequest,
    TitleSource,
    WorkdirWrite,
)
from pypsa_app.backend.schemas.agent import (
    AgentMessageParts,
    ChangeCardPart,
    ChangedFileEntry,
    ChartPart,
    CompactionPart,
    DocumentRefPart,
    LayoutAdd,
    LayoutPane,
    LayoutPart,
    MessageFailure,
    StageSurface,
    TablePart,
    TextPart,
    ToolCallPart,
)
from pypsa_app.backend.schemas.session_events import (
    WIRE_FRAME,
    MessageFrame,
    MonitorsFrame,
    PartFrame,
    ProjectFrame,
    SessionFrame,
    TextDeltaFrame,
    ToolResultFrame,
    WireFrame,
)
from pypsa_app.backend.services.assistant.announce import (
    announce_messages,
    announce_turn_opened,
)
from pypsa_app.backend.services.assistant.graph import chat_engine
from pypsa_app.backend.services.assistant.session_log import MemorySessionLog
from pypsa_app.backend.services.assistant.status import settle_message
from pypsa_app.backend.services.assistant.turn_changes import TurnChanges
from pypsa_app.backend.services.assistant.turn_input import build_turn_input
from pypsa_app.backend.services.assistant.turn_sink import (
    ChangesRecorded,
    Compacted,
    Failed,
    History,
    MonitorsChanged,
    NewPart,
    TextDelta,
    TitleProposed,
    ToolResult,
    TurnSink,
    interrupt_turn,
    paths_since,
    place,
    workdir_tree,
)
from pypsa_app.backend.services.metering.llm import (
    MeteringTransport,
    UsageContext,
    usage_context,
)
from pypsa_app.backend.services.projects.history import commit_pending
from pypsa_app.backend.services.projects.publish import (
    history_lock,
    request_publish,
)
from tests.support.agent import deps_for, handover_line, session_frames
from tests.support.agent_llm import patch_build_model
from tests.support.agent_monitors import add_run, add_session, arm_run, make_ready
from tests.support.git import clone_seeded, commits_on_top, git
from tests.support.settings import settings_override
from tests.support.turns import add_reply, own_paths
from tests.support.users import add_project, add_user
from tests.support.waiting import async_wait_for

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator
    from pathlib import Path

    from sqlalchemy.orm import Session

WINDOW = 0.01
CHART_ID = "11111111-1111-1111-1111-111111111111"
OTHER_ID = "22222222-2222-2222-2222-222222222222"
REPORT_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")


def _call(call_id: str = "c1", **fields: Any) -> NewPart:
    return NewPart(
        ToolCallPart(type="tool-call", id=call_id, name="t", args={}, **fields)
    )


def _chart(title: str = "Capacity", document: str = CHART_ID, v: int = 1) -> ChartPart:
    return ChartPart(
        type="chart",
        project_id=CHART_ID,
        address=f"chart:{document}@{v}",
        title=title,
    )


def _table(document: str = OTHER_ID, v: int = 1) -> TablePart:
    return TablePart(
        type="table", project_id=CHART_ID, address=f"table:{document}@{v}", title="T"
    )


def _ref(name: str = "Report") -> DocumentRefPart:
    return DocumentRefPart(
        type="document-ref",
        document_id=REPORT_ID,
        kind="report",
        name=name,
        version=1,
    )


async def _metered_request(turn: _Turn) -> None:
    """One model request through the metering hook, as the turn's loop makes it."""
    usage = {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7}
    body = {"model": "m", "usage": usage}

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=body)

    transport = MeteringTransport(httpx.MockTransport(handler))
    ctx = UsageContext(turn.user.id, turn.project.id, turn.id)
    url = "http://llm.test/v1/chat/completions"
    async with httpx.AsyncClient(transport=transport) as client:
        with usage_context(ctx):
            await client.post(url, json={"model": "m"})


class _Turn:
    """A streaming assistant row answering a user prompt, with its open job."""

    def __init__(self, db: Session) -> None:
        self.user = add_user(db)
        self.project: Project = add_project(db, self.user)
        self.session: AgentSession = add_session(db, self.user, self.project)
        prompt = AgentMessage(
            session_id=self.session.id,
            role="user",
            parts={"version": 1, "parts": [{"type": "text", "text": "hi"}]},
            status=MessageStatus.COMPLETE,
        )
        db.add(prompt)
        db.flush()
        row = AgentMessage(
            session_id=self.session.id,
            role="assistant",
            parts={},
            status=MessageStatus.STREAMING,
            prompt_id=prompt.id,
        )
        db.add(row)
        db.flush()
        queue.enqueue(db, "turn", row.id, group_key=f"session:{self.session.id}")
        db.commit()
        self.prompt_id = prompt.id
        self.id = row.id

    def row(self, db: Session) -> AgentMessage:
        db.expire_all()
        row = db.get(AgentMessage, self.id)
        assert row is not None
        return row

    def job_done(self, db: Session) -> bool:
        db.expire_all()
        return (
            db.query(Job).filter_by(kind="turn", ref_id=self.id).one().done_at
            is not None
        )


@pytest.fixture
def turn(engine_db: Session) -> _Turn:
    return _Turn(engine_db)


@pytest.fixture
def log() -> MemorySessionLog:
    return MemorySessionLog()


def _sink(log: MemorySessionLog, turn: _Turn) -> TurnSink:
    return TurnSink(
        log,
        turn.session.id,
        turn.id,
        parts=(),
        handover_line=handover_line,
        window=WINDOW,
    )


@pytest.fixture
def sink(turn: _Turn, log: MemorySessionLog) -> TurnSink:
    return _sink(log, turn)


@pytest.fixture
def repo(turn: _Turn, engine_db: Session, tmp_path: Path) -> Path:
    """The turn's project with a cloned workdir."""
    turn.project.workflow_sha = "a" * 40
    turn.user.email = "ada@example.org"
    engine_db.commit()
    files = {"a.py": "x\n", "notes.md": "one\n", ".gitignore": "results/\n"}
    return clone_seeded(turn.project, tmp_path, files)


def _cards(row: AgentMessage) -> list[ChangeCardPart]:
    return [p for p in _stored(row) if isinstance(p, ChangeCardPart)]


def _record(*paths: str) -> ChangesRecorded:
    return ChangesRecorded(own_paths(*paths).to_record())


async def _wire(log: MemorySessionLog, turn: _Turn) -> list[WireFrame]:
    frames = await session_frames(log, turn.session.id)
    return [WIRE_FRAME.validate_json(f.data) for f in frames]


async def _ids(log: MemorySessionLog, turn: _Turn) -> list[tuple[str, str]]:
    return [(f.id, f.event) for f in await session_frames(log, turn.session.id)]


async def _events(log: MemorySessionLog, turn: _Turn) -> list[str]:
    return [f.event for f in await session_frames(log, turn.session.id)]


def _stored(row: AgentMessage) -> list[Any]:
    return AgentMessageParts.model_validate(row.parts).parts


async def _settle_window(sink: TurnSink) -> None:
    """Wait until the sink's pump has flushed everything put so far."""
    await async_wait_for(
        lambda: True if sink._task is None or sink._task.done() else None,
        timeout=5,
        interval=WINDOW,
        message="the sink never flushed its queue",
    )


def test_place_is_the_identity_rule() -> None:
    parts = [_chart(), _ref(), TextPart(type="text", text="x")]

    assert place(parts, _chart(title="Again")) == 0
    assert place(parts, _ref("Renamed")) == 1
    assert place(parts, _chart(document=OTHER_ID)) == 3
    assert place(parts, TextPart(type="text", text="y")) == 3
    assert place([*parts, _table()], _table(v=2)) == 3
    assert place([*parts, _table()], _table(document=CHART_ID)) == 4
    parts.append(_layout("one"))
    assert place(parts, _layout("one", "two")) == 3


async def test_deltas_merge_into_one_frame_and_one_text_part(
    turn: _Turn, sink: TurnSink, log: MemorySessionLog, engine_db: Session
) -> None:
    for text in ("a", "b", "c"):
        sink.put(TextDelta(text))

    assert await sink.finish("complete") is True

    wire = await _wire(log, turn)
    assert wire[0] == TextDeltaFrame(message_id=turn.id, delta="abc")
    assert [f.event for f in wire] == ["text-delta", "message"]
    assert _stored(turn.row(engine_db)) == [TextPart(type="text", text="abc")]


async def test_a_delta_after_a_flush_gets_its_own_frame_but_joins_the_text_part(
    turn: _Turn, sink: TurnSink, log: MemorySessionLog, engine_db: Session
) -> None:
    sink.put(TextDelta("a"))
    await _settle_window(sink)
    sink.put(TextDelta("b"))

    await sink.finish("complete")

    assert await _events(log, turn) == ["text-delta", "text-delta", "message"]
    assert _stored(turn.row(engine_db)) == [TextPart(type="text", text="ab")]


async def test_a_flush_publishes_its_frames_before_it_saves_the_parts(
    turn: _Turn,
    sink: TurnSink,
    log: MemorySessionLog,
    engine_db: Session,
) -> None:
    """A reader that sees a text-delta in the log may still read empty parts.

    Another connection holds the SQLite write lock, so the flush's commit waits.
    """
    if engine_db.get_bind().dialect.name != "sqlite":
        pytest.skip("SQLite's single write lock")
    holder = get_engine().raw_connection()
    try:
        holder.execute("BEGIN IMMEDIATE")
        sink.put(TextDelta("a"))

        async def _published() -> bool | None:
            return True if await _events(log, turn) else None

        await async_wait_for(
            _published,
            timeout=5,
            interval=WINDOW,
            message="no text-delta published",
        )
        assert await _events(log, turn) == ["text-delta"]
        assert turn.row(engine_db).parts == {}
        engine_db.rollback()
        holder.commit()
    finally:
        holder.close()

    assert await sink.finish("complete") is True
    assert _stored(turn.row(engine_db)) == [TextPart(type="text", text="a")]


async def test_a_part_after_text_starts_a_new_text_part(
    turn: _Turn, sink: TurnSink, log: MemorySessionLog, engine_db: Session
) -> None:
    sink.put(TextDelta("think"))
    sink.put(_call())
    sink.put(TextDelta("tail"))
    await _settle_window(sink)

    row = turn.row(engine_db)
    assert [p.type for p in _stored(row)] == ["text", "tool-call", "text"]
    assert row.status == MessageStatus.STREAMING
    wire = await _wire(log, turn)
    assert [f.event for f in wire] == ["text-delta", "part", "text-delta"]
    assert isinstance(wire[1], PartFrame)
    assert (wire[1].message_id, wire[1].index) == (turn.id, 1)
    await sink.aclose()


async def test_a_later_version_of_a_chart_replaces_it_in_place(
    turn: _Turn, sink: TurnSink, log: MemorySessionLog, engine_db: Session
) -> None:
    sink.put(NewPart(_chart()))
    sink.put(_call())
    sink.put(NewPart(_chart(title="Again", v=2)))

    await sink.finish("complete")

    parts = _stored(turn.row(engine_db))
    assert [p.type for p in parts] == ["chart", "tool-call"]
    assert (parts[0].title, parts[0].address) == ("Again", f"chart:{CHART_ID}@2")
    indexes = [f.index for f in await _wire(log, turn) if isinstance(f, PartFrame)]
    assert indexes == [0, 1, 0]


async def test_a_second_document_ref_with_the_same_id_replaces_in_place(
    turn: _Turn, sink: TurnSink, log: MemorySessionLog, engine_db: Session
) -> None:
    sink.put(NewPart(_ref()))
    sink.put(NewPart(_ref("Renamed")))

    await sink.finish("complete")

    assert _stored(turn.row(engine_db)) == [_ref("Renamed")]
    indexes = [f.index for f in await _wire(log, turn) if isinstance(f, PartFrame)]
    assert indexes == [0, 0]


def _layout(*maps: str) -> LayoutPart:
    tabs = [StageSurface(kind="map", id=m) for m in maps]
    pane = LayoutPane(type="pane", tabs=tabs, active=0)
    return LayoutPart(type="layout", layout=pane, adds=[])


async def test_a_tool_call_appends_and_its_result_patches_the_summary_by_id(
    turn: _Turn, sink: TurnSink, log: MemorySessionLog, engine_db: Session
) -> None:
    sink.put(_call("c1"))
    sink.put(_call("c2"))
    sink.put(ToolResult(id="c1", summary="ok", touched=[]))

    await sink.finish("complete")

    parts = _stored(turn.row(engine_db))
    assert [(p.id, p.summary) for p in parts] == [("c1", "ok"), ("c2", "")]
    assert ToolResultFrame(
        message_id=turn.id, id="c1", summary="ok", touched=[]
    ) in await _wire(log, turn)


async def test_the_seed_parts_sit_before_the_turns_own(
    turn: _Turn, log: MemorySessionLog, engine_db: Session
) -> None:
    seed = [TextPart(type="text", text="seed")]
    row = turn.row(engine_db)
    row.parts = AgentMessageParts(parts=seed).model_dump(mode="json")
    engine_db.commit()
    sink = TurnSink(
        log,
        turn.session.id,
        turn.id,
        parts=seed,
        handover_line=handover_line,
        window=WINDOW,
    )

    sink.put(_call())
    sink.put(TextDelta("x"))
    await sink.finish("complete")

    assert [p.type for p in _stored(turn.row(engine_db))] == [
        "text",
        "tool-call",
        "text",
    ]
    first = next(f for f in await _wire(log, turn) if isinstance(f, PartFrame))
    assert first.index == len(seed)


async def test_usage_and_history_land_on_the_row_not_the_log(
    turn: _Turn, sink: TurnSink, log: MemorySessionLog, engine_db: Session
) -> None:
    sink.put(TextDelta("answer"))
    sink.put(History([{"k": 1}]))
    await _metered_request(turn)
    await sink.finish("complete")

    row = turn.row(engine_db)
    assert row.status == MessageStatus.COMPLETE
    assert row.completed_at is not None
    assert row.model_messages == [{"k": 1}]
    assert (row.input_tokens, row.output_tokens) == (3, 4)
    wire = await _wire(log, turn)
    assert [f.event for f in wire] == ["text-delta", "message"]
    assert isinstance(wire[-1], MessageFrame)
    assert (wire[-1].message.input_tokens, wire[-1].message.output_tokens) == (3, 4)


async def test_the_last_failure_lands_on_the_row_and_in_the_settled_frame(
    turn: _Turn, sink: TurnSink, log: MemorySessionLog, engine_db: Session
) -> None:
    sink.put(Failed(MessageFailure(kind="provider", message="first", status=502)))
    sink.put(Failed(MessageFailure(kind="budget", message="spent", status=None)))

    await sink.finish("error")

    row = turn.row(engine_db)
    assert row.status == MessageStatus.ERROR
    assert row.failure == {"kind": "budget", "message": "spent", "status": None}
    wire = await _wire(log, turn)
    assert [f.event for f in wire] == ["message"]
    assert isinstance(wire[0], MessageFrame)
    assert wire[0].message.failure == MessageFailure(kind="budget", message="spent")
    assert wire[0].message.status == MessageStatus.ERROR


async def test_finish_settles_the_row_and_its_job_in_one_commit(
    turn: _Turn, sink: TurnSink, log: MemorySessionLog, engine_db: Session
) -> None:
    sink.put(TextDelta("x"))
    seen: list[tuple[MessageStatus, bool]] = []
    real_append = log.append

    async def _append(session_id: uuid.UUID, frames: Any) -> list[str]:
        if any(event == "message" for event, _ in frames):
            seen.append((turn.row(engine_db).status, turn.job_done(engine_db)))
        return await real_append(session_id, frames)

    log.append = _append

    assert await sink.finish("complete") is True

    assert seen == [(MessageStatus.COMPLETE, True)]


async def test_each_outcome_settles_the_row_its_job_and_the_last_frame(
    log: MemorySessionLog, engine_db: Session
) -> None:
    outcomes: dict[Any, MessageStatus] = {
        "complete": MessageStatus.COMPLETE,
        "error": MessageStatus.ERROR,
        "cancelled": MessageStatus.CANCELLED,
        "interrupted": MessageStatus.INTERRUPTED,
    }
    for outcome, status in outcomes.items():
        turn = _Turn(engine_db)
        sink = _sink(log, turn)
        sink.put(TextDelta("x"))

        await sink.finish(outcome)

        row = turn.row(engine_db)
        assert row.status == status
        assert _stored(row) == [TextPart(type="text", text="x")]
        assert turn.job_done(engine_db), outcome
        last = (await _wire(log, turn))[-1]
        assert isinstance(last, MessageFrame)
        assert last.message.status == status
        assert last.message.completed_at is not None
        assert last.message.failure is None


async def test_the_settled_frame_is_last_and_carries_the_change_card(
    turn: _Turn,
    sink: TurnSink,
    log: MemorySessionLog,
    engine_db: Session,
    repo: Path,
) -> None:
    (repo / "a.py").write_text("y\n")
    sink.put(_record("a.py"))
    sink.put(TextDelta("x"))

    await sink.finish("complete")

    (card,) = _cards(turn.row(engine_db))
    # The turn's own settled card offers Undo.
    assert card.undoable
    wire = await _wire(log, turn)
    assert [f.event for f in wire] == ["text-delta", "message"]
    last = wire[-1]
    assert isinstance(last, MessageFrame)
    assert last.message.id == turn.id
    assert last.message.parts.parts == [TextPart(type="text", text="x"), card]
    assert last.message.parts_seq == (await _ids(log, turn))[0][0]


async def test_a_turn_end_requests_a_publish_with_its_message_id(
    turn: _Turn,
    sink: TurnSink,
    engine_db: Session,
) -> None:
    settings_override(mode="server")
    sink.put(TextDelta("x"))

    await sink.finish("complete")

    engine_db.expire_all()
    [request] = engine_db.scalars(select(StorePublishRequest)).all()
    assert (request.project_id, request.cause, request.message_id) == (
        turn.project.id,
        "turn",
        turn.id,
    )


async def test_a_title_proposal_writes_the_name_and_publishes_session_then_project(
    turn: _Turn, sink: TurnSink, log: MemorySessionLog, engine_db: Session
) -> None:
    turn.project.name_is_default = True
    engine_db.commit()
    sink.put(TextDelta("x"))
    sink.put(TitleProposed("Peak load", "Grid study"))
    sink.put(_call())

    await sink.finish("complete")

    engine_db.expire_all()
    session = engine_db.get(AgentSession, turn.session.id)
    assert session is not None
    assert session.name == "Peak load"
    assert session.title_source == TitleSource.GENERATED
    wire = await _wire(log, turn)
    assert [f.event for f in wire] == [
        "text-delta",
        "part",
        "session",
        "project",
        "message",
    ]
    assert isinstance(wire[2], SessionFrame)
    assert wire[2].name == "Peak load"
    assert wire[3] == ProjectFrame(project_id=turn.project.id, name="Grid study")


async def test_a_title_proposal_in_an_editors_session_names_the_session_alone(
    turn: _Turn, sink: TurnSink, log: MemorySessionLog, engine_db: Session
) -> None:
    turn.project.name_is_default = True
    turn.project.members[0].role = ProjectRole.EDITOR
    engine_db.commit()
    name = turn.project.name
    sink.put(TextDelta("x"))
    sink.put(TitleProposed("Peak load", "Grid study"))
    sink.put(_call())

    await sink.finish("complete")

    engine_db.expire_all()
    session = engine_db.get(AgentSession, turn.session.id)
    assert session is not None
    assert session.name == "Peak load"
    assert (turn.project.name, turn.project.name_is_default) == (name, True)
    assert await _events(log, turn) == ["text-delta", "part", "session", "message"]


async def test_a_title_refused_by_a_user_rename_publishes_nothing(
    turn: _Turn, sink: TurnSink, log: MemorySessionLog, engine_db: Session
) -> None:
    session = engine_db.get(AgentSession, turn.session.id)
    assert session is not None
    session.title_source = TitleSource.USER
    engine_db.commit()
    sink.put(TextDelta("x"))
    sink.put(TitleProposed("Peak load", None))
    sink.put(_call())

    await sink.finish("complete")

    assert await _events(log, turn) == ["text-delta", "part", "message"]


async def test_monitors_changed_publishes_the_current_monitor_list(
    turn: _Turn, sink: TurnSink, log: MemorySessionLog, engine_db: Session
) -> None:
    run = add_run(engine_db, project=turn.project)
    monitor = arm_run(engine_db, turn.session, run)
    engine_db.commit()
    sink.put(_call())
    sink.put(MonitorsChanged())
    await _settle_window(sink)

    wire = await _wire(log, turn)
    assert [f.event for f in wire] == ["part", "monitors"]
    assert isinstance(wire[1], MonitorsFrame)
    assert [m.id for m in wire[1].monitors] == [monitor.id]
    await sink.aclose()


async def test_a_compaction_sets_the_summary_and_publishes_a_compaction_part(
    turn: _Turn, sink: TurnSink, log: MemorySessionLog, engine_db: Session
) -> None:
    sink.put(TextDelta("answer"))
    sink.put(History([{"k": 1}]))
    sink.put(Compacted("the gist"))

    await sink.finish("complete")

    row = turn.row(engine_db)
    assert row.compact_summary == "the gist"
    marker = CompactionPart(type="compaction")
    assert _stored(row) == [TextPart(type="text", text="answer"), marker]
    assert PartFrame(message_id=turn.id, index=1, part=marker) in await _wire(log, turn)


async def test_parts_seq_is_the_id_of_the_last_live_frame_of_the_flush(
    turn: _Turn, sink: TurnSink, log: MemorySessionLog, engine_db: Session
) -> None:
    sink.put(_call())
    sink.put(TextDelta("x"))
    sink.put(TitleProposed("T", None))
    await _settle_window(sink)

    row = turn.row(engine_db)
    assert row.parts["version"] == 1
    assert [p["type"] for p in row.parts["parts"]] == ["tool-call", "text"]
    ids = await _ids(log, turn)
    assert [event for _, event in ids] == ["part", "text-delta", "session"]
    assert row.parts_seq == ids[1][0]

    sink.put(History([{"k": 1}]))
    await _settle_window(sink)

    assert turn.row(engine_db).parts_seq == ids[1][0]
    await sink.aclose()


async def test_a_settled_row_makes_the_next_flush_report_gone(
    turn: _Turn, sink: TurnSink, engine_db: Session
) -> None:
    sink.put(TextDelta("x"))
    await _settle_window(sink)
    assert not sink.gone.is_set()
    assert settle_message(engine_db, turn.id, MessageStatus.CANCELLED)
    engine_db.commit()
    assert not turn.job_done(engine_db)

    sink.put(_call())
    await _settle_window(sink)

    assert sink.gone.is_set()
    assert turn.job_done(engine_db)
    assert await sink.finish("complete") is False
    row = turn.row(engine_db)
    assert row.status == MessageStatus.CANCELLED
    assert [p.type for p in _stored(row)] == ["text"]


async def test_a_deleted_row_makes_finish_report_gone(
    turn: _Turn, sink: TurnSink, engine_db: Session
) -> None:
    sink.put(TextDelta("x"))
    engine_db.delete(turn.row(engine_db))
    engine_db.commit()

    assert await sink.finish("complete") is False
    assert sink.gone.is_set()
    assert turn.job_done(engine_db)


async def test_finish_on_a_row_settled_elsewhere_closes_the_job(
    turn: _Turn, sink: TurnSink, log: MemorySessionLog, engine_db: Session
) -> None:
    sink.put(TextDelta("x"))
    assert settle_message(engine_db, turn.id, MessageStatus.CANCELLED)
    engine_db.commit()
    assert not turn.job_done(engine_db)

    assert await sink.finish("complete") is False

    assert turn.row(engine_db).status == MessageStatus.CANCELLED
    assert turn.job_done(engine_db)
    assert await _events(log, turn) == ["text-delta"]


async def test_aclose_stops_flushing_without_settling(
    turn: _Turn, sink: TurnSink, engine_db: Session
) -> None:
    sink.put(_call())

    await sink.aclose()

    assert turn.row(engine_db).status == MessageStatus.STREAMING
    assert not turn.job_done(engine_db)


async def test_a_flush_folds_only_the_entries_it_took(
    turn: _Turn, engine_db: Session
) -> None:
    committed: list[tuple[str, list[str]]] = []

    class _PutsDuringAppend(MemorySessionLog):
        calls = 0

        async def append(self, session_id: uuid.UUID, frames: Any) -> list[str]:
            self.calls += 1
            if self.calls == 1:
                sink.put(TextDelta("late"))
            if self.calls == 2:
                row = turn.row(engine_db)
                committed.append((row.parts_seq, [p.type for p in _stored(row)]))
            return await super().append(session_id, frames)

    log = _PutsDuringAppend()
    sink = TurnSink(
        log,
        turn.session.id,
        turn.id,
        parts=(),
        handover_line=handover_line,
        window=WINDOW,
    )
    sink.put(_call())
    sink.put(TitleProposed("T", None))
    await _settle_window(sink)

    ids = await _ids(log, turn)
    assert [event for _, event in ids] == ["part", "session", "text-delta"]
    assert committed == [(ids[0][0], ["tool-call"])]
    row = turn.row(engine_db)
    assert (row.parts_seq, [p.type for p in _stored(row)]) == (
        ids[2][0],
        ["tool-call", "text"],
    )
    await sink.aclose()


@pytest.mark.parametrize(
    "note", [None, "carry on with the north sea"], ids=["no-note", "note"]
)
async def test_a_turn_that_moved_queues_the_new_steps_turn(
    turn: _Turn,
    sink: TurnSink,
    log: MemorySessionLog,
    engine_db: Session,
    note: str | None,
) -> None:
    make_ready(engine_db)
    chat_engine(engine_db).open(str(turn.session.id)).take_next(
        "s1", "study_scope", {}, note
    )
    engine_db.commit()

    assert await sink.finish("complete") is True

    engine_db.expire_all()
    rows = engine_db.scalars(
        select(AgentMessage)
        .where(AgentMessage.session_id == turn.session.id, AgentMessage.step_id == "s2")
        .order_by(AgentMessage.created_at, AgentMessage.role)
    ).all()
    by_role = {r.role: r for r in rows}
    assert set(by_role) == {"event", "assistant"}
    assert by_role["event"].parts["parts"] == [
        {"type": "text", "text": "Handed over from chat."}
    ]
    reply = by_role["assistant"]
    assert build_turn_input(engine_db, reply, []).received_note == note
    assert reply.status is MessageStatus.QUEUED
    assert reply.prompt_id == by_role["event"].id
    job = engine_db.query(Job).filter_by(kind="turn", ref_id=reply.id).one()
    assert job.done_at is None
    announced = [
        f.id for f in await session_frames(log, turn.session.id) if f.event == "message"
    ]
    assert len(announced) >= 3


def _move_turn(engine_db: Session, turn: _Turn, hops: list[str]) -> None:
    """Hand the session over along `hops` and put the turn on the last step but one."""
    document = chat_engine(engine_db).open(str(turn.session.id))
    step_id = "s1"
    steps = [step_id]
    for target in hops:
        step_id = document.take_next(step_id, target, {}, None)
        steps.append(step_id)
    turn.row(engine_db).step_id = steps[-2]
    engine_db.commit()


async def _queued_turns(engine_db: Session) -> int:
    engine_db.expire_all()
    return engine_db.query(Job).filter_by(kind="turn", done_at=None).count()


@pytest.mark.parametrize(
    ("hops", "queued"),
    [(["study_scope", "chat"], 1), (["study_scope", "chat", "study_scope"], 0)],
)
async def test_a_chain_of_handover_turns_stops_queueing_without_user_input(
    turn: _Turn, sink: TurnSink, engine_db: Session, hops: list[str], queued: int
) -> None:
    _move_turn(engine_db, turn, hops)

    await sink.finish("complete")

    assert await _queued_turns(engine_db) == queued


@pytest.mark.parametrize(
    ("hops", "outcome"), [([], "complete"), (["study_scope"], "error")]
)
async def test_a_turn_that_did_not_move_or_failed_queues_nothing(
    turn: _Turn, sink: TurnSink, engine_db: Session, hops: list[str], outcome: str
) -> None:
    for target in hops:
        chat_engine(engine_db).open(str(turn.session.id)).take_next(
            "s1", target, {}, None
        )
    engine_db.commit()

    await sink.finish(outcome)

    engine_db.expire_all()
    assert engine_db.query(Job).filter_by(kind="turn").count() == 1
    assert (
        engine_db.query(AgentMessage)
        .filter(AgentMessage.session_id == turn.session.id)
        .count()
        == 2
    )


def test_interrupt_turn_keeps_the_parts_and_closes_the_job(
    turn: _Turn, engine_db: Session
) -> None:
    row = turn.row(engine_db)
    row.parts = {"version": 1, "parts": [{"type": "text", "text": "half"}]}
    engine_db.commit()

    assert interrupt_turn(engine_db, turn.id) is True
    engine_db.commit()

    row = turn.row(engine_db)
    assert row.status == MessageStatus.INTERRUPTED
    assert row.parts["parts"] == [{"type": "text", "text": "half"}]
    assert turn.job_done(engine_db)
    assert interrupt_turn(engine_db, turn.id) is False


async def test_announce_messages_publishes_each_row_to_its_own_session_and_skips_gone(
    turn: _Turn, log: MemorySessionLog, engine_db: Session
) -> None:
    other = _Turn(engine_db)

    await announce_messages(log, [turn.id, uuid.uuid4(), other.id])

    mine = await _wire(log, turn)
    theirs = await _wire(log, other)
    assert [f.event for f in mine] == ["message"]
    assert isinstance(mine[0], MessageFrame)
    assert mine[0].message.id == turn.id
    assert isinstance(theirs[0], MessageFrame)
    assert (len(theirs), theirs[0].message.id) == (1, other.id)


async def test_announce_turn_opened_orders_prompt_then_reply(
    turn: _Turn, log: MemorySessionLog
) -> None:
    await announce_turn_opened(log, turn.id)

    wire = await _wire(log, turn)
    rows = [f.message.id for f in wire if isinstance(f, MessageFrame)]
    assert rows == [turn.prompt_id, turn.id]
    assert [f.event for f in wire] == ["message", "message"]


async def test_announce_turn_opened_on_a_gone_reply_publishes_nothing(
    turn: _Turn, log: MemorySessionLog
) -> None:
    await announce_turn_opened(log, uuid.uuid4())

    assert await _events(log, turn) == []


async def test_finish_waits_out_a_write_lock_another_connection_holds(
    turn: _Turn,
    sink: TurnSink,
    engine_db: Session,
    tmp_path: Path,
    request: pytest.FixtureRequest,
) -> None:
    """The worker's claim holds the SQLite write lock while a turn settles.

    Server mode has a bucket, so the settle requests a publish, a read then a write.
    """
    if engine_db.get_bind().dialect.name != "sqlite":
        pytest.skip("SQLite's single write lock")
    settings_override(mode="server", app={"data_dir": str(tmp_path)})
    sink.put(TextDelta("x"))
    await _settle_window(sink)
    locking = threading.Event()

    def on_execute(*args: Any) -> None:
        if args[2] == "BEGIN IMMEDIATE":
            locking.set()

    event.listen(get_engine(), "before_cursor_execute", on_execute)
    request.addfinalizer(
        lambda: event.remove(get_engine(), "before_cursor_execute", on_execute)
    )
    holder = get_engine().raw_connection()
    try:
        holder.execute("BEGIN IMMEDIATE")
        finishing = asyncio.create_task(sink.finish("error"))
        await async_wait_for(
            lambda: locking.is_set() or None,
            timeout=10,
            message="finish never asked for the write lock",
        )
        assert not finishing.done()
        holder.commit()

        assert await finishing is True
    finally:
        holder.close()

    assert turn.row(engine_db).status == MessageStatus.ERROR
    assert turn.job_done(engine_db)


async def test_a_recorded_change_lands_on_the_row_and_each_record_replaces_the_last(
    turn: _Turn, sink: TurnSink, engine_db: Session
) -> None:
    first = TurnChanges()
    first.note_run(uuid.UUID("11111111-1111-1111-1111-111111111112"))
    last = TurnChanges()
    last.note_study("lock_scope")
    sink.put(ChangesRecorded(first.to_record()))
    sink.put(ChangesRecorded(last.to_record()))

    await sink.finish("error")

    # The end of the turn also notes that its files are committed.
    assert turn.row(engine_db).turn_changes == {**last.to_record(), "committed": True}


async def test_an_interrupted_turn_keeps_its_record(
    turn: _Turn, sink: TurnSink, engine_db: Session
) -> None:
    sink.put(ChangesRecorded({"runs": ["11111111-1111-1111-1111-111111111112"]}))
    await _settle_window(sink)

    assert interrupt_turn(engine_db, turn.id) is True
    engine_db.commit()

    row = turn.row(engine_db)
    assert row.status == MessageStatus.INTERRUPTED
    assert row.turn_changes == {"runs": ["11111111-1111-1111-1111-111111111112"]}
    await sink.aclose()


def test_place_keeps_one_change_card_per_message() -> None:
    live = ChangeCardPart(type="change-card", files=[])
    parts = [TextPart(type="text", text="x"), live]

    assert place(parts, live.model_copy(update={"live": True})) == 1


def _returned(tool_name: str, content: object = None) -> ToolReturnPart:
    return ToolReturnPart(
        tool_name=tool_name, content=content or {}, tool_call_id="call"
    )


@pytest.mark.parametrize(
    ("result", "noted"),
    [
        (_returned("settle_spec", {"key": "question"}), ["settle_spec"]),
        (_returned("settle_spec", {"error": "refused"}), []),
        (
            RetryPromptPart(
                tool_name="settle_spec", content="bad args", tool_call_id="call"
            ),
            [],
        ),
    ],
)
async def test_only_a_study_call_that_went_through_notes_a_step(
    turn: _Turn,
    engine_db: Session,
    result: ToolReturnPart | RetryPromptPart,
    noted: list[str],
) -> None:
    changes = TurnChanges()
    deps = deps_for(
        engine_db, user=turn.user, project_row=turn.project, turn_changes=changes
    )
    study = Effects(touches=("study",), part=None)

    await note_changes(deps, result, study)

    assert changes.study_steps == noted


def _edit_workdir(repo: Path, changes: TurnChanges) -> None:
    """Edit ``a.py`` as a tool call of the turn does."""
    (repo / "a.py").write_text("y\n")
    changes.note_paths(["a.py"])


async def test_the_settled_card_merges_the_files_and_is_not_live(
    turn: _Turn,
    sink: TurnSink,
    engine_db: Session,
    repo: Path,
) -> None:
    run = add_run(engine_db, project=turn.project, configfile="cfg.yaml")
    changes = TurnChanges()
    changes.note_run(run.id)
    changes.note_opened(
        [
            LayoutAdd(
                surface=StageSurface(kind="report", id=str(REPORT_ID)),
                slot="side",
                anchor=None,
            )
        ]
    )
    _edit_workdir(repo, changes)
    live = changes.card(engine_db, live=True)
    assert live is not None
    sink.put(NewPart(live))
    sink.put(ChangesRecorded(changes.to_record()))

    await sink.finish("complete")

    (card,) = [p for p in _stored(turn.row(engine_db)) if isinstance(p, ChangeCardPart)]
    assert card.live is False
    assert card.files == [
        ChangedFileEntry(path="a.py", status="modified", additions=1, deletions=1)
    ]
    assert card.commit
    assert card.parent
    assert card.commit != card.parent
    assert [t.action for t in card.tabs] == ["opened"]
    assert [r.run_id for r in card.runs] == [run.id]


async def test_an_empty_turn_settles_with_no_card(
    turn: _Turn, sink: TurnSink, engine_db: Session
) -> None:
    stale = ChangeCardPart(type="change-card", files=[], live=True)
    sink.put(NewPart(stale))

    await sink.finish("complete")

    assert not [
        p for p in _stored(turn.row(engine_db)) if isinstance(p, ChangeCardPart)
    ]


async def test_a_workdir_only_turn_gives_a_files_only_card(
    turn: _Turn, sink: TurnSink, engine_db: Session, repo: Path
) -> None:
    changes = TurnChanges()
    _edit_workdir(repo, changes)
    sink.put(ChangesRecorded(changes.to_record()))

    await sink.finish("complete")

    (card,) = [p for p in _stored(turn.row(engine_db)) if isinstance(p, ChangeCardPart)]
    assert [(f.path, f.status) for f in card.files] == [("a.py", "modified")]
    assert card.live is False
    assert (card.runs, card.documents, card.tabs, card.study_steps) == ([], [], [], [])


async def test_a_live_card_is_read_off_the_event_loop(
    turn: _Turn, engine_db: Session, request: pytest.FixtureRequest
) -> None:
    changes = TurnChanges()
    changes.note_run(add_run(engine_db, project=turn.project).id)
    deps = deps_for(
        engine_db, user=turn.user, project_row=turn.project, turn_changes=changes
    )
    loop_thread = threading.get_ident()
    read_on: set[int] = set()

    def on_execute(*_args: object) -> None:
        read_on.add(threading.get_ident())

    event.listen(get_engine(), "before_cursor_execute", on_execute)
    request.addfinalizer(
        lambda: event.remove(get_engine(), "before_cursor_execute", on_execute)
    )

    await note_changes(deps, _returned("run_config"), None)

    assert read_on
    assert loop_thread not in read_on


async def test_a_turn_that_edits_a_tracked_file_ends_in_one_commit(
    turn: _Turn, sink: TurnSink, engine_db: Session, repo: Path
) -> None:
    (repo / "a.py").write_text("y\n")
    sink.put(_record("a.py"))
    sink.put(TextDelta("## Raised the **cap**\n\nDetails."))

    await sink.finish("complete")

    email = "assistant@pypsa-app.invalid"
    assert commits_on_top(repo, "%an <%ae>|%s") == [
        f"PyPSA assistant <{email}>|Edit a.py"
    ]
    trailers = git("log", "-1", "--format=%(trailers:only)", cwd=repo)
    assert trailers.splitlines() == [
        f"Session: {turn.session.id}",
        f"Turn: {turn.id}",
        f"Requested-by: {turn.user.username} <{turn.user.username}@localhost>",
    ]
    (card,) = _cards(turn.row(engine_db))
    assert card.commit == git("rev-parse", "HEAD", cwd=repo)
    assert card.parent == git("rev-parse", "HEAD^", cwd=repo)
    assert [(f.path, f.status) for f in card.files] == [("a.py", "modified")]
    assert card.restorable


async def test_a_turn_with_ignored_edits_alone_adds_no_commit(
    turn: _Turn, sink: TurnSink, engine_db: Session, repo: Path
) -> None:
    (repo / "results").mkdir()
    (repo / "results" / "out.csv").write_text("1\n")
    sink.put(TextDelta("Ran it"))

    await sink.finish("complete")

    assert commits_on_top(repo) == []
    assert _cards(turn.row(engine_db)) == []


async def test_a_write_by_another_user_between_tool_calls_is_not_in_the_turn(
    turn: _Turn, sink: TurnSink, engine_db: Session, repo: Path
) -> None:
    bob = add_user(engine_db, username="bob")
    (repo / "a.py").write_text("y\n")
    (repo / "notes.md").write_text("bob\n")
    engine_db.add(
        WorkdirWrite(
            project_id=turn.project.id, path="notes.md", user_id=bob.id, cause="write"
        )
    )
    engine_db.commit()
    sink.put(_record("a.py"))
    sink.put(TextDelta("Done"))

    await sink.finish("complete")

    assert commits_on_top(repo) == ["PyPSA assistant|Edit a.py", "bob|Edit notes.md"]
    (card,) = _cards(turn.row(engine_db))
    assert [f.path for f in card.files] == ["a.py"]


async def test_a_cancelled_turn_commits(
    turn: _Turn, sink: TurnSink, engine_db: Session, repo: Path
) -> None:
    (repo / "a.py").write_text("y\n")
    sink.put(_record("a.py"))

    await sink.finish("cancelled")

    assert commits_on_top(repo) == ["PyPSA assistant|Edit a.py"]
    assert _cards(turn.row(engine_db))[0].commit


async def test_a_regenerated_replys_card_covers_the_replaced_reply(
    turn: _Turn, sink: TurnSink, engine_db: Session, repo: Path, log: MemorySessionLog
) -> None:
    (repo / "a.py").write_text("first\n")
    sink.put(_record("a.py"))
    await sink.finish("complete")
    turn.row(engine_db).active = False
    engine_db.commit()
    prompt = engine_db.get(AgentMessage, turn.prompt_id)
    second = add_reply(engine_db, prompt, None, status=MessageStatus.STREAMING)
    (repo / "notes.md").write_text("second\n")
    again = TurnSink(
        log,
        turn.session.id,
        second.id,
        parts=[],
        handover_line=handover_line,
        window=WINDOW,
    )
    again.put(_record("notes.md"))

    await again.finish("complete")

    engine_db.refresh(second)
    (card,) = _cards(second)
    assert [f.path for f in card.files] == ["a.py", "notes.md"]
    assert card.parent == git("rev-parse", "HEAD~2", cwd=repo)
    assert card.commit == git("rev-parse", "HEAD", cwd=repo)


@pytest.mark.parametrize(
    ("absorbed", "restorable"),
    [(True, False), (False, True)],
    ids=["committed", "no-commit"],
)
async def test_a_card_over_an_untracked_attempts_commits_offers_no_undo(
    turn: _Turn,
    sink: TurnSink,
    engine_db: Session,
    repo: Path,
    log: MemorySessionLog,
    absorbed: bool,  # noqa: FBT001
    restorable: bool,  # noqa: FBT001
) -> None:
    if absorbed:
        # An edit of the user's that the commit at the turn's start missed.
        (repo / "notes.md").write_text("the user's\n")
    sink.put(ChangesRecorded(TurnChanges(untracked=True).to_record()))
    await sink.finish("complete")
    turn.row(engine_db).active = False
    engine_db.commit()
    prompt = engine_db.get(AgentMessage, turn.prompt_id)
    second = add_reply(engine_db, prompt, None, status=MessageStatus.STREAMING)
    (repo / "a.py").write_text("second\n")
    again = TurnSink(
        log,
        turn.session.id,
        second.id,
        parts=[],
        handover_line=handover_line,
        window=WINDOW,
    )
    again.put(_record("a.py"))

    await again.finish("complete")

    engine_db.refresh(second)
    (card,) = _cards(second)
    assert card.restorable is restorable


@contextlib.contextmanager
def _refusing_commits(wd: Path) -> Iterator[None]:
    """Make git fail to move HEAD or its branch, as another git process would."""
    lock = wd / ".git" / "HEAD.lock"
    lock.touch(exist_ok=False)
    try:
        yield
    finally:
        lock.unlink()


@pytest.mark.parametrize("committed_before", [False, True])
async def test_a_failed_commit_settles_the_turn_and_the_next_commit_is_the_turns(
    turn: _Turn,
    sink: TurnSink,
    engine_db: Session,
    repo: Path,
    committed_before: bool,  # noqa: FBT001
) -> None:
    if committed_before:
        # As a run dispatch does in the middle of a turn.
        (repo / "a.py").write_text("before the run\n")
        turn.row(engine_db).turn_changes = _record("a.py").record
        engine_db.commit()
        commit_pending(turn.project.id, user_id=None, turn_id=turn.id)
    (repo / "a.py").write_text("y\n")
    sink.put(_record("a.py"))
    sink.put(TextDelta("Done"))

    with _refusing_commits(repo):
        assert await sink.finish("complete") is True

    row = turn.row(engine_db)
    assert row.status == MessageStatus.COMPLETE
    assert turn.job_done(engine_db)
    before = commits_on_top(repo)

    commit_pending(turn.project.id, user_id=turn.user.id)

    assert commits_on_top(repo) == [*before, "PyPSA assistant|Edit a.py"]
    assert git("show", "HEAD:a.py", cwd=repo) == "y"


@pytest.mark.parametrize("edited", [True, False])
async def test_a_file_the_history_refuses_is_named_on_the_card_of_a_turn_with_edits(
    turn: _Turn,
    sink: TurnSink,
    engine_db: Session,
    repo: Path,
    edited: bool,  # noqa: FBT001
) -> None:
    settings_override(mode="server", networks={"max_upload_size_mb": 1})
    (repo / "big.bin").write_bytes(b"x" * ((1 << 20) + 1))
    if edited:
        (repo / "a.py").write_text("y\n")
        sink.put(_record("a.py"))
    sink.put(TextDelta("Done"))

    await sink.finish("complete")

    row = turn.row(engine_db)
    assert row.status == MessageStatus.COMPLETE
    assert commits_on_top(repo) == []
    cards = _cards(row)
    assert len(cards) == edited
    for card in cards:
        assert card.uncommitted is not None
        assert card.uncommitted.startswith("'big.bin' is larger than the 1 MB")
        assert not card.undoable


async def test_a_turn_end_waits_for_a_publish_without_holding_it_up(
    turn: _Turn,
    sink: TurnSink,
    engine_db: Session,
    repo: Path,
    request: pytest.FixtureRequest,
) -> None:
    (repo / "a.py").write_text("y\n")
    sink.put(_record("a.py"))
    await _settle_window(sink)
    held = threading.Event()
    committing = threading.Event()
    proceed = threading.Event()

    def on_execute(*args: Any) -> None:
        # The commit's first read, just ahead of the history lock.
        if "workdir_writes" in args[2]:
            committing.set()

    def publisher() -> None:
        with history_lock(turn.project.id):
            held.set()
            assert proceed.wait(10)
            # A publish writes rows that point at the message, under the lock.
            with new_session() as db:
                request_publish(db, turn.project.id, cause="turn", message_id=turn.id)
                db.commit()

    publishing = asyncio.create_task(asyncio.to_thread(publisher))
    await asyncio.to_thread(held.wait, 10)
    event.listen(get_engine(), "before_cursor_execute", on_execute)
    request.addfinalizer(
        lambda: event.remove(get_engine(), "before_cursor_execute", on_execute)
    )
    finishing = asyncio.create_task(sink.finish("complete"))
    await async_wait_for(
        lambda: committing.is_set() or None,
        timeout=10,
        message="the turn never got to its commit",
    )
    assert not finishing.done()
    proceed.set()

    async with asyncio.timeout(20):
        await publishing
        assert await finishing is True
    assert commits_on_top(repo) == ["PyPSA assistant|Edit a.py"]


@pytest.mark.parametrize("commit_fails", [False, True])
async def test_a_turn_starts_by_committing_what_changed_before_it(
    turn: _Turn,
    sink: TurnSink,
    engine_db: Session,
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    commit_fails: bool,  # noqa: FBT001
) -> None:
    (repo / "notes.md").write_text("outside\n")

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str]:
        (repo / "a.py").write_text("y\n")
        yield "Done"

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream))
    make_ready(engine_db)
    turn_input = build_turn_input(engine_db, turn.row(engine_db), [])
    engine_db.commit()
    signals = JobSignals(cancel=asyncio.Event(), stop=asyncio.Event())
    signals.stop.set()

    refusal = _refusing_commits(repo) if commit_fails else contextlib.nullcontext()
    with refusal:
        outcome = await turn_job.run(
            turn_input, sink, signals, surface=None, state=turn_job.TurnState()
        )
    if not commit_fails:
        sink.put(_record("a.py"))
    await sink.finish(outcome)

    row = turn.row(engine_db)
    assert row.status == MessageStatus.COMPLETE, row.parts
    if commit_fails:
        # The turn's commit may hold the earlier edit, so Undo leaves the files.
        assert row.turn_changes["untracked"]
        assert not _cards(row)[0].restorable
    else:
        assert commits_on_top(repo) == [
            f"{turn.user.username}|Changes made outside the app",
            "PyPSA assistant|Edit a.py",
        ]


@pytest.mark.asyncio
async def test_an_upload_after_an_interrupted_turn_is_its_uploaders(
    turn: _Turn, sink: TurnSink, repo: Path, engine_db: Session
) -> None:
    sink.put(_record("a.py"))
    (repo / "a.py").write_text("agent\n")
    await sink.finish("interrupted")

    (repo / "a.py").write_text("uploaded\n")
    commit_pending(turn.project.id, user_id=turn.user.id)

    assert commits_on_top(repo)[-1].startswith(f"{turn.user.username}|")


@pytest.fixture
def mine(turn: _Turn, engine_db: Session, tmp_path: Path) -> Path:
    """The turn's project in a registered folder that the app has seen once."""
    turn.project.path = str(tmp_path / "mine")
    engine_db.commit()
    files = {"a.py": "x\n", "notes.md": "one\n"}
    wd = clone_seeded(turn.project, tmp_path, files)
    commit_pending(turn.project.id, user_id=turn.user.id)
    return wd


def _switch_to_other_branch(wd: Path) -> None:
    git("switch", "-c", "other", cwd=wd)
    (wd / "notes.md").write_text("other\n")
    (wd / "new.md").write_text("new\n")
    git("add", "-A", cwd=wd)
    git("commit", "-m", "mine", cwd=wd)


async def test_the_turn_after_a_users_commit_holds_its_own_changes_alone(
    turn: _Turn, sink: TurnSink, engine_db: Session, mine: Path
) -> None:
    _switch_to_other_branch(mine)

    before = workdir_tree(turn.project.id)
    assert before is not None
    (mine / "a.py").write_text("y\n")
    sink.put(_record(*paths_since(turn.project.id, before, turn.id)))
    await sink.finish("complete")

    (card,) = _cards(turn.row(engine_db))
    assert [f.path for f in card.files] == ["a.py"]
    assert card.restorable


async def test_a_switch_during_a_turn_stays_out_of_its_diff(
    turn: _Turn, sink: TurnSink, engine_db: Session, mine: Path
) -> None:
    before = workdir_tree(turn.project.id)
    assert before is not None
    _switch_to_other_branch(mine)
    (mine / "a.py").write_text("y\n")

    paths = paths_since(turn.project.id, before, turn.id)
    assert paths == {"a.py"}
    sink.put(_record(*paths))
    await sink.finish("complete")

    (card,) = _cards(turn.row(engine_db))
    assert [f.path for f in card.files] == ["a.py"]


async def test_a_file_the_turn_changes_after_a_switch_brought_it_is_its_own(
    turn: _Turn, mine: Path
) -> None:
    before = workdir_tree(turn.project.id)
    assert before is not None
    _switch_to_other_branch(mine)
    commit_pending(turn.project.id, user_id=turn.user.id)
    (mine / "notes.md").write_text("by the turn\n")

    assert paths_since(turn.project.id, before, turn.id) == {"notes.md"}
