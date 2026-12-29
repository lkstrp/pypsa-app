"""What a report write stores when saved reports cite charts."""

from __future__ import annotations

import re
import uuid
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.models import AgentMessage
from pypsa_app.backend.schemas.address import Address
from pypsa_app.backend.schemas.directive import (
    Citation,
    chart_directive,
    citations,
    cite_directive,
    parse_chart_directives,
    recite,
    table_citations,
)
from pypsa_app.backend.schemas.documents import (
    ChartBody,
    ChartDocumentResponse,
    ReportBody,
)
from pypsa_app.backend.schemas.limits import DOCUMENT_TEXT_MAX
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.documents import reports, service, store
from pypsa_app.backend.services.pointers.uses import uses_of
from tests.support.agent_monitors import add_session
from tests.support.documents import table_body
from tests.support.users import add_project, add_user, editor_access

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.charts import ChartDefinition
    from pypsa_app.backend.services.access.policy import Access


@pytest.fixture
def access(db: Session) -> Access:
    user = add_user(db)
    return editor_access(add_project(db, user), user)


def definition(metric: str = "optimal_capacity") -> ChartDefinition:
    return parse_definition(
        {
            "source": "statistics",
            "form": "bar",
            "query": {"metric": metric},
            "networks": ["a.record"],
        }
    )


def inline(metric: str = "optimal_capacity", **frame: str) -> str:
    return chart_directive(definition(metric), frame)


def make(db: Session, access: Access, markdown: str) -> uuid.UUID:
    return service.create(db, access, "report", "R", ReportBody(markdown=markdown)).id


def text_of(db: Session, access: Access, report_id: uuid.UUID) -> str:
    body = service.read(db, access, report_id).body
    assert isinstance(body, ReportBody)
    return body.markdown


def save(db: Session, access: Access, report_id: uuid.UUID, markdown: str) -> str:
    """Save over the newest version and return the stored text."""
    version = service.read(db, access, report_id).version.number
    service.save(
        db,
        access,
        report_id,
        version=version,
        body=ReportBody(markdown=markdown),
    )
    return text_of(db, access, report_id)


def version_of(db: Session, access: Access, report_id: uuid.UUID) -> int:
    return service.read(db, access, report_id).version.number


def chart_at(db: Session, access: Access, address: str) -> ChartDocumentResponse:
    found = service.resolve(db, access, Address.parse(address))
    assert isinstance(found, ChartDocumentResponse)
    return found


def charts(db: Session, access: Access) -> list[str]:
    """The names of the listed charts, sorted."""
    return sorted(c.name for c in service.list_documents(db, access, "chart"))


def attrs_of(markdown: str) -> list[dict[str, str]]:
    return [leaf.attrs for leaf in parse_chart_directives(markdown)]


def test_saving_an_inline_directive_stores_a_citation_of_a_new_listed_chart(
    db: Session, access: Access
) -> None:
    report = make(db, access, "# T\n")

    stored = save(
        db,
        access,
        report,
        f"# T\n\n{inline(title='Capacity', caption='Cap')}\nafter\n",
    )

    [attrs] = attrs_of(stored)
    assert set(attrs) == {"address", "id", "title", "caption"}
    assert re.fullmatch(r"[0-9a-f]{8}", attrs["id"])
    line = cite_directive(
        attrs["address"], attrs["id"], {"title": "Capacity", "caption": "Cap"}
    )
    assert stored == f"# T\n\n{line}\nafter\n"
    chart = chart_at(db, access, attrs["address"])
    assert attrs["address"] == f"chart:{chart.id}"
    assert chart.name == "Capacity"
    assert chart.body == ChartBody(definition=definition(), caption="Cap")
    assert charts(db, access) == ["Capacity"]


def test_a_new_report_with_an_untitled_chart_names_it_by_its_definition(
    db: Session, access: Access
) -> None:
    report = make(db, access, inline())

    [attrs] = attrs_of(text_of(db, access, report))

    assert chart_at(db, access, attrs["address"]).name == "Optimal capacity"


def test_saving_the_same_inline_text_again_keeps_the_document_and_the_id(
    db: Session, access: Access
) -> None:
    text = f"# T\n\n{inline()}\n"
    report = make(db, access, "")
    first = save(db, access, report, text)
    version = version_of(db, access, report)

    again = save(db, access, report, text)

    assert again == first
    assert version_of(db, access, report) == version
    assert charts(db, access) == ["Optimal capacity"]


def test_two_equal_inline_charts_cite_one_document_under_two_ids(
    db: Session, access: Access
) -> None:
    report = make(db, access, f"{inline()}\n\n{inline()}\n")

    first, second = attrs_of(text_of(db, access, report))

    assert first["address"] == second["address"]
    assert first["id"] != second["id"]
    assert charts(db, access) == ["Optimal capacity"]


def test_an_equal_inline_chart_without_a_frame_does_not_take_over_another_lines(
    db: Session, access: Access
) -> None:
    text = f"{inline(title='In 2030', caption='Costs double.')}\n\n{inline()}\n"
    report = make(db, access, text)

    stored = text_of(db, access, report)
    framed, bare = attrs_of(stored)
    assert framed["address"] != bare["address"]
    chart = chart_at(db, access, bare["address"])
    assert (chart.name, chart.body.caption) == ("Optimal capacity", None)
    assert save(db, access, report, text) == stored


def test_inserting_a_chart_above_leaves_the_id_below_unchanged(
    db: Session, access: Access
) -> None:
    report = make(db, access, f"{inline()}\n")
    [below] = attrs_of(text_of(db, access, report))

    # an editor that has not yet taken over the citation sends the inline line again
    stored = save(db, access, report, f"{inline('curtailment')}\n\n{inline()}\n")

    above, kept = attrs_of(stored)
    assert kept == below
    assert above["id"] != below["id"]
    assert above["address"] != below["address"]
    assert charts(db, access) == ["Curtailment", "Optimal capacity"]


def test_a_citation_sent_without_its_id_takes_the_one_it_had(
    db: Session, access: Access
) -> None:
    report = make(db, access, inline())
    stored = text_of(db, access, report)
    [attrs] = attrs_of(stored)
    version = version_of(db, access, report)

    again = save(db, access, report, cite_directive(attrs["address"]))

    assert again == stored
    assert version_of(db, access, report) == version


def test_a_duplicated_directive_line_gets_its_own_id(
    db: Session, access: Access
) -> None:
    report = make(db, access, inline())
    line = text_of(db, access, report)

    first, copy = attrs_of(save(db, access, report, f"{line}\n\n{line}\n"))

    assert first == attrs_of(line)[0]
    assert copy["address"] == first["address"]
    assert re.fullmatch(r"[0-9a-f]{8}", copy["id"])
    assert copy["id"] != first["id"]


@pytest.mark.parametrize(
    ("authored", "kept"), [("fig-1.a_b", True), ("-bad", False), ("a b", False)]
)
def test_an_authored_id_is_kept_when_it_can_name_a_place(
    db: Session,
    access: Access,
    authored: str,
    kept: bool,  # noqa: FBT001 - parametrized
) -> None:
    report = make(db, access, cite_directive(f"chart:{uuid.uuid4()}", authored))

    [attrs] = attrs_of(text_of(db, access, report))

    assert (attrs["id"] == authored) is kept
    assert re.fullmatch(r"[0-9a-f]{8}" if not kept else r"fig-1\.a_b", attrs["id"])


def add_chart(
    db: Session,
    access: Access,
    name: str = "Kept",
    *,
    listed: bool = True,
    metric: str = "optimal_capacity",
) -> str:
    created = service.create(
        db,
        access,
        "chart",
        name,
        ChartBody(definition=definition(metric)),
        listed=listed,
    )
    return f"chart:{created.id}"


@pytest.mark.parametrize(
    ("line", "stored"),
    [
        (
            '::chart{source="statistics" networks="{nope" title="T"}',
            '::chart{id="x" source="statistics" networks="{nope" title="T"}',
        ),
        (
            '::chart{source="statistics" id="bad id" title="T}',
            '::chart{id="x" source="statistics" title="T}',
        ),
        ("::chart", '::chart{id="x"}'),
        ("::chart{}  \r", '::chart{id="x"}  \r'),
        (
            '::chart{address="nonsense" title="T"}',
            '::chart{address="nonsense" id="x" title="T"}',
        ),
    ],
    ids=["bad-json", "unterminated-quote", "bare", "trailing-space", "bad-address"],
)
def test_a_line_that_cannot_be_read_stays_apart_from_its_id(
    db: Session, access: Access, line: str, stored: str
) -> None:
    report = make(db, access, line)

    text = text_of(db, access, report)

    [attrs] = attrs_of(text)
    assert re.fullmatch(r"[0-9a-f]{8}", attrs["id"])
    assert text == stored.replace('id="x"', f'id="{attrs["id"]}"')
    assert save(db, access, report, text) == text
    assert charts(db, access) == []


def test_an_invalid_inline_line_sent_again_adds_no_version(
    db: Session, access: Access
) -> None:
    line = '::chart{source="nope"}'
    report = make(db, access, line)
    stored = text_of(db, access, report)

    assert save(db, access, report, line) == stored
    assert version_of(db, access, report) == 1


def test_an_inline_line_in_a_code_fence_is_untouched(
    db: Session, access: Access
) -> None:
    text = f"```\n{inline()}\n```\n"

    report = make(db, access, text)

    assert text_of(db, access, report) == text
    assert charts(db, access) == []


def test_line_endings_are_kept(db: Session, access: Access) -> None:
    report = make(db, access, f"a\r\n{inline()}\r\nb\r\n")

    stored = text_of(db, access, report)

    [attrs] = attrs_of(stored)
    line = cite_directive(attrs["address"], attrs["id"])
    assert stored == f"a\r\n{line}\r\nb\r\n"


def test_edit_text_and_restore_settle_too(db: Session, access: Access) -> None:
    unsettled = f"old\n\n{inline()}\n"
    report = store.add(
        db,
        access.project.id,
        "report",
        "R",
        ReportBody(markdown=unsettled),
        author_id=access.user.id,
    ).id
    db.commit()
    save(db, access, report, "")

    service.restore(db, access, report, 1)
    [restored] = attrs_of(text_of(db, access, report))
    reports.edit_text(db, access, report, "old", f"new\n\n{inline('curtailment')}")

    above, kept = attrs_of(text_of(db, access, report))
    assert kept == restored
    assert set(above) == {"address", "id"}
    assert charts(db, access) == ["Curtailment", "Optimal capacity"]


def test_an_edit_that_settles_to_the_same_text_adds_no_version(
    db: Session, access: Access
) -> None:
    report = make(db, access, inline())
    stored = text_of(db, access, report)

    reports.edit_text(db, access, report, stored, inline())

    assert text_of(db, access, report) == stored
    assert version_of(db, access, report) == 1


def test_restoring_the_newest_version_adds_none(db: Session, access: Access) -> None:
    report = make(db, access, inline())

    service.restore(db, access, report, 1)

    assert version_of(db, access, report) == 1


def test_citing_an_unlisted_chart_lists_it(db: Session, access: Access) -> None:
    address = add_chart(db, access, listed=False)
    report = make(db, access, "")
    assert charts(db, access) == []

    save(db, access, report, cite_directive(address, "one"))

    assert charts(db, access) == ["Kept"]


def test_an_inline_chart_equal_to_one_cited_above_cites_it(
    db: Session, access: Access
) -> None:
    address = add_chart(db, access, "Optimal capacity", listed=False)

    report = make(db, access, f"{cite_directive(f'{address}@1')}\n\n{inline()}")

    assert [a["address"] for a in attrs_of(text_of(db, access, report))] == [
        f"{address}@1",
        f"{address}@1",
    ]
    assert charts(db, access) == ["Optimal capacity"]


def test_the_previous_versions_chart_is_compared_as_it_was_shown(
    db: Session, access: Access
) -> None:
    address = add_chart(db, access)
    report = make(db, access, cite_directive(address, "one"))
    chart_id = chart_at(db, access, address).id
    service.save(
        db,
        access,
        chart_id,
        version=1,
        body=ChartBody(definition=definition("curtailment")),
    )

    [attrs] = attrs_of(save(db, access, report, inline()))

    assert attrs["address"] != address
    assert attrs["id"] != "one"


def test_a_citation_of_a_missing_version_or_another_project_stays(
    db: Session, access: Access
) -> None:
    owner = add_user(db, username="other")
    elsewhere = editor_access(add_project(db, owner, name="Elsewhere"), owner)
    foreign = add_chart(db, elsewhere, listed=False)
    mine = add_chart(db, access, listed=False)
    text = "\n\n".join(
        [
            cite_directive(foreign, "a"),
            cite_directive(f"{mine}@9", "b"),
            cite_directive(f"{mine}@99999999999999999999", "c"),
            cite_directive("chart:not-an-id", "d"),
        ]
    )

    report = make(db, access, text)

    assert text_of(db, access, report) == text
    assert charts(db, access) == []
    assert charts(db, elsewhere) == []


def test_a_text_that_settles_past_the_limit_is_refused(
    db: Session, access: Access
) -> None:
    report = make(db, access, "")
    line = f'::chart{{address="chart:{uuid.uuid4()}"}}\n'
    text = line + "a" * (DOCUMENT_TEXT_MAX - len(line))

    with pytest.raises(UnprocessableError, match="markdown"):
        save(db, access, report, text)

    assert text_of(db, access, report) == ""


def test_citations_lists_every_chart_line_outside_a_fence() -> None:
    cited = cite_directive("chart:abc@2", "one", {"title": "T"})
    text = f"# T\n\n{cited}\n```\n{cited}\n```\n{inline()}\n"

    first, second = citations(text)

    assert first == Citation(
        id="one",
        address=Address(surface="chart:abc", version=2),
        line=3,
        attrs={"address": "chart:abc@2", "id": "one", "title": "T"},
    )
    assert (second.id, second.address, second.line) == (None, None, 7)


def test_recite_repoints_one_place_and_keeps_its_frame() -> None:
    other = cite_directive("chart:abc", "one")
    text = f'{other}\r\n{inline(title="T", width="1/2")[:-1]} id="two"}}\r\nend\n'

    stored = recite(text, "two", "chart:xyz")

    cited = cite_directive("chart:xyz", "two", {"title": "T", "width": "1/2"})
    assert stored == f"{other}\r\n{cited}\r\nend\n"


def test_recite_refuses_an_id_no_chart_has() -> None:
    with pytest.raises(NotFoundError, match="'two'"):
        recite(cite_directive("chart:abc", "one"), "two", "chart:xyz")


def test_an_unsettled_previous_version_hands_on_its_id(
    db: Session, access: Access
) -> None:
    line = inline().replace("{", '{id="old" ', 1)
    report = store.add(
        db,
        access.project.id,
        "report",
        "R",
        ReportBody(markdown=line),
        author_id=access.user.id,
    ).id
    db.commit()

    [attrs] = attrs_of(save(db, access, report, inline()))

    assert attrs["id"] == "old"
    assert attrs["address"].startswith("chart:")
    assert charts(db, access) == ["Optimal capacity"]


def unlisted_table(db: Session, access: Access) -> str:
    return service.create(db, access, "table", None, table_body(), listed=False).address


def test_table_citations_reads_table_lines_outside_fences() -> None:
    one, two = (f"table:{uuid.UUID(int=n)}" for n in (1, 2))
    markdown = "\n".join(
        [
            f'::table{{address="{one}" caption="Capacity"}}',
            "```",
            f'::table{{address="{two}"}}',
            "```",
            f'::table{{address="{two}@3"}}',
            "::table",
            '::table{address="nonsense"}',
            f'::table{{address="chart:{uuid.UUID(int=3)}"}}',
            f'see ::table{{address="{two}"}}',
        ]
    )

    assert table_citations(markdown) == [
        Address.parse(one),
        Address.parse(f"{two}@3"),
    ]


def test_a_cited_table_becomes_listed_and_shows_the_report_as_a_use(
    db: Session, access: Access
) -> None:
    address = unlisted_table(db, access)
    markdown = f'# T\n\n::table{{address="{address}"}}\n'

    report = make(db, access, markdown)

    assert text_of(db, access, report) == markdown
    [listed] = service.list_documents(db, access, "table")
    assert listed.address == address
    [use] = uses_of(db, access, address)
    assert (use.holder, use.address, use.title, use.pinned) == (
        "report",
        f"report:{report}",
        "R",
        False,
    )


def test_a_report_reads_the_networks_of_its_cited_tables(
    db: Session, access: Access
) -> None:
    address = unlisted_table(db, access)
    markdown = f':network{{id="b.nc"}}\n::table{{address="{address}"}}\n'
    report = make(db, access, markdown)

    found = reports.network_paths(db, access.project.id, {report: markdown})

    assert found == {report: ["b.nc", "a.nc"]}


def test_undo_keeps_a_table_of_the_turn_that_a_report_cites(
    db: Session, access: Access
) -> None:
    session = add_session(db, access.user, access.project)
    message = AgentMessage(session_id=session.id, role="assistant", parts={})
    db.add(message)
    db.commit()
    table = service.create(
        db, access, "table", None, table_body(), listed=False, message_id=message.id
    )
    make(db, access, f'::table{{address="{table.address}"}}')

    kept = service.undo_message(db, access, message.id)

    assert kept == [table.id]
