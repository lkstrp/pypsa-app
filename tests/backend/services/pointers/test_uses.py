"""Where boards, reports, chats and stage layouts use a chart."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.models import AgentMessage, ProjectRole
from pypsa_app.backend.schemas.address import Address
from pypsa_app.backend.schemas.agent import (
    AgentMessageParts,
    ChartRefPart,
    DocumentRefPart,
    LayoutPane,
    LayoutPart,
    StageSurface,
    TablePart,
    TextPart,
)
from pypsa_app.backend.schemas.directive import (
    chart_directive,
    cite_directive,
    set_directive_id,
)
from pypsa_app.backend.schemas.documents import ReportBody
from pypsa_app.backend.services import pointers
from pypsa_app.backend.services.documents import service, store
from tests.support.agent_monitors import add_session
from tests.support.chart_world import SHOWN, ChartWorld
from tests.support.documents import add_item, compare_body, table_body
from tests.support.users import add_member, add_user, editor_access

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession, User
    from pypsa_app.backend.schemas.agent import MessagePart
    from pypsa_app.backend.schemas.documents import DocumentUse
    from pypsa_app.backend.services.access.policy import Access


class World(ChartWorld):
    """A solved record with its owner, who has a chat of their own."""

    def member(self) -> tuple[User, Access]:
        user = add_user(self.db)
        add_member(self.db, self.project, user, ProjectRole.EDITOR)
        return user, editor_access(self.project, user)

    def chat(self, user: User, name: str, *parts: MessagePart) -> AgentSession:
        """A chat of `user` whose one reply holds `parts`."""
        session = add_session(self.db, user, self.project)
        session.name = name
        self.say(session, *parts)
        return session

    def say(
        self, session: AgentSession, *parts: MessagePart, active: bool = True
    ) -> None:
        dumped = AgentMessageParts(parts=list(parts)).model_dump(mode="json")
        self.db.add(
            AgentMessage(
                session_id=session.id, role="assistant", parts=dumped, active=active
            )
        )
        self.db.commit()

    def card(self, address: str) -> ChartRefPart:
        return ChartRefPart(
            type="chart-ref",
            project_id=self.project.id,
            address=Address.parse(address),
            title="Balance",
        )

    def uses(
        self,
        address: str,
        access: Access | None = None,
        session: AgentSession | None = None,
    ) -> list[DocumentUse]:
        return pointers.uses_of(
            self.db,
            access or self.access,
            Address.parse(address),
            session_id=None if session is None else session.id,
        )


@pytest.fixture
def world(db: Session) -> World:
    return World(db)


def summary(uses: list[DocumentUse]) -> list[tuple[str, str | None, str]]:
    return [(u.holder, u.address, u.title) for u in uses]


def test_a_chart_on_a_board_in_a_report_and_in_a_chat_lists_all_three(
    world: World,
) -> None:
    place, chart = world.placed()
    report = world.report(cite_directive(chart, "cited"))
    other = world.chat(world.owner, "Earlier", world.card(chart))
    asking = world.chat(world.owner, "Now", world.card(chart))
    [on_board] = [u for u in world.uses(chart) if u.holder == "board"]

    for address in (chart, place, f"{report}#charts/cited"):
        uses = world.uses(address, session=asking)

        assert summary(uses) == [
            ("board", place, on_board.title),
            ("report", f"{report}#charts/cited", "Costs"),
            ("chat", None, "Earlier"),
        ]
        assert [u.session_id for u in uses] == [None, None, other.id]
        assert [u.pinned for u in uses] == [False, False, False]
    assert on_board.title


def test_another_members_chat_is_named_by_them_and_carries_no_id(
    world: World,
) -> None:
    _, chart = world.placed()
    user, access = world.member()
    world.chat(world.owner, "Private title", world.card(chart))

    [_, use] = world.uses(chart, access)

    assert (use.holder, use.title, use.session_id) == (
        "chat",
        f"Chat by {world.owner.username}",
        None,
    )
    assert user.username != world.owner.username


def test_a_table_shown_in_another_chat_is_a_use(world: World) -> None:
    table = service.create(
        world.db, world.access, "table", None, table_body(), listed=False
    )
    part = TablePart(
        type="table",
        project_id=world.project.id,
        address=f"table:{table.id}@1",
        title=table.name,
    )
    other = world.chat(world.owner, "Earlier", part)
    asking = world.chat(world.owner, "Now", part)

    [use] = world.uses(f"table:{table.id}", session=asking)

    assert (use.holder, use.session_id, use.pinned) == ("chat", other.id, True)


def test_a_pinned_citation_is_marked_pinned(world: World) -> None:
    _, chart = world.placed()
    world.report(cite_directive(f"{chart}@1", "cited"))
    world.chat(world.owner, "Drawn", world.card(f"{chart}@1"))

    uses = world.uses(chart)

    assert [(u.holder, u.pinned) for u in uses] == [
        ("board", False),
        ("report", True),
        ("chat", True),
    ]


def test_a_chat_that_also_shows_the_chart_unpinned_is_one_unpinned_use(
    world: World,
) -> None:
    _, chart = world.placed()
    session = world.chat(world.owner, "Drawn", world.card(f"{chart}@1"))
    world.say(session, world.card(chart))

    [_, use] = world.uses(chart)

    assert (use.holder, use.pinned) == ("chat", False)


def test_a_dropped_reply_or_a_mention_in_text_is_no_use(world: World) -> None:
    _, chart = world.placed()
    session = world.chat(
        world.owner, "Talk", TextPart(type="text", text=f"See {chart}.")
    )
    world.say(session, world.card(chart), active=False)

    assert [u.holder for u in world.uses(chart)] == ["board"]


def test_a_report_citing_a_recipe_slot_appears_in_that_slots_uses(
    world: World,
) -> None:
    slot = f"network:{world.path}#results/{SHOWN}"
    # The same board, its path written another way.
    cited = f"network:./{world.path}#results/{SHOWN}"
    report = world.report(cite_directive(cited, "cited"))

    for address in (slot, f"{report}#charts/cited"):
        uses = world.uses(address)

        assert [(u.holder, u.address) for u in uses] == [
            ("board", slot),
            ("report", f"{report}#charts/cited"),
        ]


def test_a_report_citing_the_board_figure_counts_for_its_chart(
    world: World,
) -> None:
    place, chart = world.placed()
    report = world.report(cite_directive(place, "cited"))

    uses = world.uses(chart)

    assert [(u.holder, u.address) for u in uses] == [
        ("board", place),
        ("report", f"{report}#charts/cited"),
    ]


def test_a_stage_layout_showing_a_report_is_one_use_per_chat(world: World) -> None:
    report = world.report("text")
    ident = report.removeprefix("report:")
    pane = LayoutPane(
        type="pane", tabs=[StageSurface(kind="report", id=ident)], active=0
    )
    layout = LayoutPart(type="layout", layout=pane, adds=[], lines=[])
    session = world.chat(world.owner, "Stage", layout)
    world.say(session, layout)
    chip = DocumentRefPart(
        type="document-ref", document_id=ident, kind="report", name="Costs", version=1
    )
    wrote = world.chat(world.owner, "Writer", chip)

    uses = world.uses(report)

    assert [(u.holder, u.title, u.session_id) for u in uses] == [
        ("chat", "Writer", wrote.id),
        ("layout", "Stage", session.id),
    ]
    assert world.uses(report, session=session) == uses[:1]


@pytest.mark.parametrize("kind", ["chart", "table"])
def test_an_open_item_tab_is_no_use(world: World, kind: str) -> None:
    ident = str(add_item(world.db, world.project, kind).id)
    pane = LayoutPane(type="pane", tabs=[StageSurface(kind=kind, id=ident)], active=0)
    world.chat(world.owner, "Stage", LayoutPart(type="layout", layout=pane, adds=[]))

    assert world.uses(f"{kind}:{ident}") == []


def test_a_chart_line_kept_inline_has_no_uses(world: World) -> None:
    # A definition no chart document could be made of stays in the report as written.
    line = set_directive_id(chart_directive(compare_body().definition), "kept")
    body = ReportBody(markdown=line)
    report = store.add(
        world.db,
        world.project.id,
        "report",
        "Old",
        body,
        author_id=world.owner.id,
        message_id=None,
    )
    world.db.commit()

    assert world.uses(f"report:{report.id}#charts/kept") == []
