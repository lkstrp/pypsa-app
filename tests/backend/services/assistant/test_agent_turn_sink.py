"""`TurnSink`: the part fold, the live frames before the commit, the session
frames after it, and the terminal writes."""

from __future__ import annotations

import asyncio
import threading
import uuid
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from pydantic_ai.messages import RetryPromptPart, ToolReturnPart
from sqlalchemy import event, select

from pypsa_app.backend.agent.effects import Effects
from pypsa_app.backend.agent.events import note_changes
from pypsa_app.backend.database import get_engine
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    Job,
    MessageStatus,
    Project,
    StorePublishRequest,
    TitleSource,
)
from pypsa_app.backend.schemas.agent import (
    AgentMessageParts,
    ChangeCardPart,
    ChangedFileEntry,
    ChartPart,
    CompactionPart,
    LayoutAdd,
    LayoutPane,
    LayoutPart,
    MessageFailure,
    ReportRefPart,
    StageSurface,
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
from pypsa_app.backend.services.assistant import turn_sink
from pypsa_app.backend.services.assistant.announce import (
    announce_messages,
    announce_turn_opened,
)
from pypsa_app.backend.services.assistant.graph import chat_engine
from pypsa_app.backend.services.assistant.session_log import MemorySessionLog
from pypsa_app.backend.services.assistant.status import settle_message
from pypsa_app.backend.services.assistant.turn_changes import TurnChanges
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
    place,
    snapshot_turn_base,
)
from pypsa_app.backend.services.metering.llm import (
    MeteringTransport,
    UsageContext,
    usage_context,
)
from tests.support.agent import deps_for, handover_line, session_frames
from tests.support.agent_monitors import add_run, add_session, arm_run
from tests.support.git import clone_seeded
from tests.support.settings import settings_override
from tests.support.users import add_project, add_user
from tests.support.waiting import async_wait_for

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

WINDOW = 0.01
CHART_ID = "11111111-1111-1111-1111-111111111111"
REPORT_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")


def _call(call_id: str = "c1", **fields: Any) -> NewPart:
    return NewPart(
        ToolCallPart(type="tool-call", id=call_id, name="t", args={}, **fields)
    )


def _chart(title: str = "Capacity", networks: tuple[str, ...] = ("n1",)) -> ChartPart:
    return ChartPart.model_validate(
        {
            "type": "chart",
            "project_id": CHART_ID,
            "definition": {
                "source": "statistics",
                "form": "bar",
                "query": {"metric": "optimal_capacity"},
                "networks": list(networks),
            },
            "title": title,
        }
    )


def _ref(name: str = "Report") -> ReportRefPart:
    return ReportRefPart(type="report-ref", report_id=REPORT_ID, name=name)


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


@pytest.fixture
def sink(turn: _Turn, log: MemorySessionLog) -> TurnSink:
    return TurnSink(
        log,
        turn.session.id,
        turn.id,
        parts=(),
        handover_line=handover_line,
        window=WINDOW,
    )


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
    assert place(parts, _chart(networks=("n2",))) == 3
    assert place(parts, TextPart(type="text", text="y")) == 3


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


async def test_a_second_chart_with_the_same_definition_replaces_in_place(
    turn: _Turn, sink: TurnSink, log: MemorySessionLog, engine_db: Session
) -> None:
    sink.put(NewPart(_chart()))
    sink.put(_call())
    sink.put(NewPart(_chart(title="Again")))

    await sink.finish("complete")

    parts = _stored(turn.row(engine_db))
    assert [p.type for p in parts] == ["chart", "tool-call"]
    assert parts[0].title == "Again"
    indexes = [f.index for f in await _wire(log, turn) if isinstance(f, PartFrame)]
    assert indexes == [0, 1, 0]


async def test_a_second_report_ref_with_the_same_id_replaces_in_place(
    turn: _Turn, sink: TurnSink, log: MemorySessionLog, engine_db: Session
) -> None:
    sink.put(NewPart(_ref()))
    sink.put(NewPart(_ref("Renamed")))

    await sink.finish("complete")

    assert _stored(turn.row(engine_db)) == [_ref("Renamed")]
    indexes = [f.index for f in await _wire(log, turn) if isinstance(f, PartFrame)]
    assert indexes == [0, 0]


def _layout(*lines: str) -> LayoutPart:
    tab = StageSurface(kind="map", id="europe")
    pane = LayoutPane(type="pane", tabs=[tab], active=0)
    return LayoutPart(type="layout", layout=pane, adds=[], lines=list(lines))


async def test_a_second_layout_part_replaces_the_first_in_place(
    turn: _Turn, sink: TurnSink, log: MemorySessionLog, engine_db: Session
) -> None:
    sink.put(NewPart(_layout("one")))
    sink.put(NewPart(TextPart(type="text", text="x")))
    sink.put(NewPart(_layout("one", "two")))

    await sink.finish("complete")

    stored = _stored(turn.row(engine_db))
    assert [p for p in stored if isinstance(p, LayoutPart)] == [_layout("one", "two")]
    indexes = [f.index for f in await _wire(log, turn) if isinstance(f, PartFrame)]
    assert indexes == [0, 1, 0]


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


@pytest.mark.parametrize(
    ("outcome", "status"),
    [
        ("complete", MessageStatus.COMPLETE),
        ("error", MessageStatus.ERROR),
        ("cancelled", MessageStatus.CANCELLED),
        ("interrupted", MessageStatus.INTERRUPTED),
    ],
)
async def test_finish_maps_the_outcome_to_the_terminal_status(
    turn: _Turn,
    sink: TurnSink,
    log: MemorySessionLog,
    engine_db: Session,
    outcome: Any,
    status: MessageStatus,
) -> None:
    sink.put(TextDelta("x"))

    await sink.finish(outcome)

    row = turn.row(engine_db)
    assert row.status == status
    assert _stored(row) == [TextPart(type="text", text="x")]
    assert turn.job_done(engine_db)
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
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    files = [ChangedFileEntry(path="a.py", status="M", additions=1, deletions=0)]
    card = ChangeCardPart(type="change-card", files=files, from_tree="a", to_tree="b")
    monkeypatch.setattr(turn_sink, "snapshot_turn", lambda *_a: card)
    sink.put(TextDelta("x"))

    await sink.finish("complete")

    # The turn's own settled card offers Undo.
    card = card.model_copy(update={"undoable": True})
    assert _stored(turn.row(engine_db))[-1] == card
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


async def test_a_turn_that_moved_queues_the_new_steps_turn(
    turn: _Turn, sink: TurnSink, log: MemorySessionLog, engine_db: Session
) -> None:
    chat_engine(engine_db).open(str(turn.session.id)).take_next(
        "s1", "study_scope", {}, None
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


async def test_one_handover_turn_may_hand_over_again(
    turn: _Turn, sink: TurnSink, engine_db: Session
) -> None:
    _move_turn(engine_db, turn, ["study_scope", "chat"])

    await sink.finish("complete")

    assert await _queued_turns(engine_db) == 1


async def test_a_chain_of_handover_turns_stops_queueing_without_user_input(
    turn: _Turn, sink: TurnSink, engine_db: Session
) -> None:
    _move_turn(engine_db, turn, ["study_scope", "chat", "study_scope"])

    await sink.finish("complete")

    assert await _queued_turns(engine_db) == 0


async def test_the_handover_note_is_the_event_text(
    turn: _Turn, sink: TurnSink, engine_db: Session
) -> None:
    chat_engine(engine_db).open(str(turn.session.id)).take_next(
        "s1", "study_scope", {}, "carry on with the north sea"
    )
    engine_db.commit()

    await sink.finish("complete")

    engine_db.expire_all()
    event_row = engine_db.scalars(
        select(AgentMessage).where(
            AgentMessage.session_id == turn.session.id, AgentMessage.role == "event"
        )
    ).one()
    assert event_row.parts["parts"][0]["text"] == "carry on with the north sea"


async def test_a_turn_that_did_not_move_queues_nothing(
    turn: _Turn, sink: TurnSink, engine_db: Session
) -> None:
    await sink.finish("complete")

    engine_db.expire_all()
    assert engine_db.query(Job).filter_by(kind="turn").count() == 1
    assert (
        engine_db.query(AgentMessage)
        .filter(AgentMessage.session_id == turn.session.id)
        .count()
        == 2
    )


async def test_a_turn_that_moved_and_failed_queues_nothing(
    turn: _Turn, sink: TurnSink, engine_db: Session
) -> None:
    chat_engine(engine_db).open(str(turn.session.id)).take_next(
        "s1", "study_scope", {}, None
    )
    engine_db.commit()

    await sink.finish("error")

    engine_db.expire_all()
    assert engine_db.query(Job).filter_by(kind="turn").count() == 1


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

    assert turn.row(engine_db).turn_changes == last.to_record()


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
    live = ChangeCardPart(type="change-card", files=[], from_tree=None, to_tree=None)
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


async def test_a_run_started_mid_turn_emits_a_live_card(
    turn: _Turn, engine_db: Session
) -> None:
    run = add_run(engine_db, project=turn.project, configfile="cfg.yaml")
    changes = TurnChanges()
    changes.note_run(run.id)
    deps = deps_for(
        engine_db, user=turn.user, project_row=turn.project, turn_changes=changes
    )

    out = await note_changes(deps, _returned("run_config"), None)

    assert [type(o) for o in out] == [ChangesRecorded, NewPart]
    card = out[1].part
    assert isinstance(card, ChangeCardPart)
    assert card.live is True
    assert [(r.run_id, r.name) for r in card.runs] == [(run.id, "cfg.yaml")]
    assert card.files == []


def _edit_workdir(
    turn: _Turn, engine_db: Session, root: Path, changes: TurnChanges
) -> None:
    """Give the turn a real workdir whose ``a.py`` its tool calls edit."""
    turn.project.workflow_sha = "a" * 40
    engine_db.commit()
    wd = clone_seeded(turn.project, root, {"a.py": "x\n"})
    snapshot_turn_base(turn.project.id, turn.id)
    (wd / "a.py").write_text("y\n")
    changes.note_paths(["a.py"])


async def test_the_settled_card_merges_the_files_and_is_not_live(
    turn: _Turn,
    sink: TurnSink,
    engine_db: Session,
    tmp_path: Path,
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
    _edit_workdir(turn, engine_db, tmp_path, changes)
    live = changes.card(engine_db, [], None, None, live=True)
    assert live is not None
    sink.put(NewPart(live))
    sink.put(ChangesRecorded(changes.to_record()))

    await sink.finish("complete")

    (card,) = [p for p in _stored(turn.row(engine_db)) if isinstance(p, ChangeCardPart)]
    assert card.live is False
    assert card.files == [
        ChangedFileEntry(path="a.py", status="modified", additions=1, deletions=1)
    ]
    assert card.from_tree
    assert card.to_tree
    assert card.from_tree != card.to_tree
    assert [(o.slot, o.count) for o in card.opened] == [("side", 1)]
    assert [r.run_id for r in card.runs] == [run.id]


async def test_an_empty_turn_settles_with_no_card(
    turn: _Turn, sink: TurnSink, engine_db: Session
) -> None:
    stale = ChangeCardPart(
        type="change-card", files=[], from_tree=None, to_tree=None, live=True
    )
    sink.put(NewPart(stale))

    await sink.finish("complete")

    assert not [
        p for p in _stored(turn.row(engine_db)) if isinstance(p, ChangeCardPart)
    ]


async def test_a_workdir_only_turn_gives_a_files_only_card(
    turn: _Turn, sink: TurnSink, engine_db: Session, tmp_path: Path
) -> None:
    changes = TurnChanges()
    _edit_workdir(turn, engine_db, tmp_path, changes)
    sink.put(ChangesRecorded(changes.to_record()))

    await sink.finish("complete")

    (card,) = [p for p in _stored(turn.row(engine_db)) if isinstance(p, ChangeCardPart)]
    assert [(f.path, f.status) for f in card.files] == [("a.py", "modified")]
    assert card.live is False
    assert (card.runs, card.reports, card.opened, card.study_steps) == ([], [], [], [])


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
