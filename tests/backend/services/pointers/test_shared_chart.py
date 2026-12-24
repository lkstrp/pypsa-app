"""One chart, from the chat that drew it to the board and report that share it."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from pypsa_app.backend.agent import charts_tools, effects
from pypsa_app.backend.agent.events import ref_parts
from pypsa_app.backend.models import AgentMessage, Document
from pypsa_app.backend.schemas.address import Address
from pypsa_app.backend.schemas.agent import AgentMessageParts
from pypsa_app.backend.schemas.directive import (
    chart_directive,
    cite_directive,
    definition_payload,
    parse_chart_directives,
)
from pypsa_app.backend.schemas.documents import ReportBody
from pypsa_app.backend.services import boards, pointers
from pypsa_app.backend.services.assistant.session import delete_agent_session
from pypsa_app.backend.services.boards.service import resolve_figure
from pypsa_app.backend.services.documents import service as documents
from pypsa_app.backend.services.documents import store
from tests.support.agent import deps_for, run_context
from tests.support.agent_monitors import add_session
from tests.support.networks import add_example_project
from tests.support.users import admin_user, editor_access

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session

# A slot the network board starts with.
SLOT = "balance-horizon"


class Conversation:
    """A chat on a solved record, whose every turn runs one chart tool."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.user = admin_user(db)
        record = add_example_project(db, self.user)
        assert record.project is not None
        self.project = record.project
        self.path = record.path
        self.access = editor_access(self.project)
        self.session = add_session(db, self.user, self.project)

    async def turn(
        self, tool: Callable[..., Any], *args: object, **kwargs: object
    ) -> dict[str, Any]:
        """Run `tool` as a reply, which keeps the parts its result adds."""
        message = AgentMessage(session_id=self.session.id, role="assistant", parts={})
        self.db.add(message)
        self.db.commit()
        deps = deps_for(
            self.db, user=self.user, project_row=self.project, session=self.session
        )
        deps.message_id = message.id
        result = await tool(run_context(deps), *args, **kwargs)
        assert "error" not in result, result
        declared = effects.of(charts_tools.toolset.tools[tool.__name__].tool_def)
        parts = [new.part for new in ref_parts(declared, result)]
        message.parts = AgentMessageParts(parts=parts).model_dump(mode="json")
        self.db.commit()
        return result

    def definition(self, fold: int) -> dict[str, Any]:
        """The slot's recipe folded `fold` times, as the model sends it."""
        found = resolve_figure(
            self.db, self.access, "results", self.path, SLOT, draw_hidden=True
        )
        return definition_payload(found.definition.model_copy(update={"fold": fold}))

    def fold(self, address: str) -> int:
        self.db.expire_all()
        shown = pointers.resolve_chart(self.db, self.access, address)
        return shown.definition.model_dump()["fold"]

    def charts(self) -> dict[uuid.UUID, bool]:
        """Every chart document and whether it is listed."""
        self.db.expire_all()
        found = self.db.scalars(select(Document).where(Document.kind == "chart"))
        return {d.id: d.listed for d in found}

    def lines(self, report: uuid.UUID) -> list[tuple[str, str]]:
        """The id and address of each chart line of a report, in order."""
        self.db.expire_all()
        body = store.current(self.db, [report])[report].body
        found = parse_chart_directives(ReportBody.model_validate(body).markdown)
        return [(leaf.attrs["id"], leaf.attrs["address"]) for leaf in found]

    def board(self) -> boards.Board:
        self.db.expire_all()
        return boards.board(self.db, self.access, "results", self.path)


async def test_one_chart_from_its_chat_to_a_board_and_a_report(
    engine_db: Session,
) -> None:
    chat = Conversation(engine_db)
    db, access = chat.db, chat.access

    drawn = await chat.turn(charts_tools.create_chart, chat.definition(2))
    chart_id = uuid.UUID(Address.parse(drawn["address"]).id)
    chart = f"chart:{chart_id}"
    assert chat.charts() == {chart_id: False}
    assert documents.list_documents(db, access, "chart") == []

    refined = await chat.turn(
        charts_tools.adjust_chart, drawn["address"], chat.definition(3)
    )
    assert refined["address"] == f"{chart}@2"
    assert (chat.fold(drawn["address"]), chat.fold(chart)) == (2, 3)

    placed = await chat.turn(
        charts_tools.place_charts, [{"address": chart}], network=chat.path
    )
    [entry] = [p["entry_id"] for p in placed["placed"]]
    place = f"network:{chat.path}#results/{entry}"
    report = documents.create(
        db, access, "report", "Costs", {"markdown": cite_directive(chart, "c0")}
    )
    line = f"{report.address}#charts/c0"
    assert chat.charts() == {chart_id: True}
    assert [d.id for d in documents.list_documents(db, access, "chart")] == [chart_id]
    uses = pointers.uses_of(
        db, access, Address.parse(chart), session_id=chat.session.id
    )
    assert [(u.holder, u.address) for u in uses] == [("board", place), ("report", line)]

    unplaced = await chat.turn(charts_tools.create_chart, chat.definition(6))
    attempt = uuid.UUID(Address.parse(unplaced["address"]).id)

    everywhere = await chat.turn(charts_tools.adjust_chart, place, chat.definition(4))
    assert everywhere["address"] == f"{chart}@3"
    assert (chat.fold(place), chat.fold(line)) == (4, 4)

    alone = await chat.turn(
        charts_tools.adjust_chart, line, chat.definition(5), scope=line
    )
    copy_id = uuid.UUID(Address.parse(alone["address"]).id)
    copy = f"chart:{copy_id}"
    assert copy_id not in (chart_id, attempt)
    assert chat.lines(report.id) == [("c0", copy)]
    assert (chat.fold(place), chat.fold(line)) == (4, 5)

    above = chart_directive(
        boards.board(db, access, "results", chat.path).figures[0].definition
    )
    body = store.current(db, [report.id])[report.id]
    documents.save(
        db,
        access,
        report.id,
        version=body.number,
        body={"markdown": f"{above}\n\n{body.body['markdown']}"},
    )
    [first, below] = chat.lines(report.id)
    assert first[0] != "c0"
    assert below == ("c0", copy)
    read = await chat.turn(charts_tools.read_chart, line)
    assert (read["place"], read["definition"]["fold"]) == (line, 5)

    assert attempt in chat.charts()
    delete_agent_session(chat.session, db)
    left = chat.charts()
    assert (left[chart_id], left[copy_id]) == (True, True)
    assert attempt not in left

    documents.delete(db, access, chart_id)
    assert chat.board().missing == [entry]
    boards.remove_entry(db, access, "results", chat.path, entry)
    assert chat.board().missing == []
