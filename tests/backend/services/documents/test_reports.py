"""The report rules: slugs, text edits, headings and network paths."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import ForbiddenError, UnprocessableError
from pypsa_app.backend.models import ProjectRole
from pypsa_app.backend.schemas.directive import cite_directive
from pypsa_app.backend.schemas.documents import (
    ChartBody,
    ReportBody,
)
from pypsa_app.backend.schemas.limits import DOCUMENT_TEXT_MAX
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.documents import reports, service
from tests.support.cpu import best_cpu_ms
from tests.support.users import add_project, add_user, editor_access

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.access.policy import Access


@pytest.fixture
def access(db: Session) -> Access:
    user = add_user(db)
    return editor_access(add_project(db, user), user)


def make(db: Session, access: Access, name: str, markdown: str = "") -> uuid.UUID:
    return service.create(db, access, "report", name, ReportBody(markdown=markdown)).id


def text_of(db: Session, access: Access, report_id: uuid.UUID) -> str:
    body = service.read(db, access, report_id).body
    assert isinstance(body, ReportBody)
    return body.markdown


def test_slugs_are_kebab_case_and_suffixed_on_a_collision(
    db: Session, access: Access
) -> None:
    a = make(db, access, "Q3 Results!")
    b = make(db, access, "Q3 results")
    c = make(db, access, "???")

    slugs = [service.read(db, access, i).slug for i in (a, b, c)]

    assert slugs == ["q3-results", "q3-results-2", "report"]
    assert reports.resolve_slug(db, access, "q3-results-2").id == b


def test_an_unknown_slug_names_the_projects_reports(
    db: Session, access: Access
) -> None:
    make(db, access, "One")
    make(db, access, "Two")

    with pytest.raises(reports.ReportNotFoundError) as refused:
        reports.resolve_slug(db, access, "three")

    assert refused.value.detail == (
        "No report 'three' in this project. Reports: two (Two), one (One)."
    )
    assert refused.value.body()["candidates"] == [
        {"slug": "two", "name": "Two"},
        {"slug": "one", "name": "One"},
    ]
    assert reports.candidates(db, access) == refused.value.candidates


def test_edit_text_replaces_one_match_and_returns_the_old_text(
    db: Session, access: Access
) -> None:
    doc = make(db, access, "R", "alpha beta")

    saved, before = reports.edit_text(db, access, doc, "beta", "gamma")

    assert before == "alpha beta"
    assert saved.body == ReportBody(markdown="alpha gamma")
    assert saved.version.number == 2


def test_an_edit_that_changes_nothing_adds_no_version(
    db: Session, access: Access
) -> None:
    doc = make(db, access, "R", "alpha beta")

    saved, _ = reports.edit_text(db, access, doc, "beta", "beta")

    assert saved.version.number == 1


@pytest.mark.parametrize(
    ("text", "old", "match"),
    [
        ("alpha", "zeta", "not found"),
        ("aa aa", "aa", r"not unique in the report \(2 matches\)"),
        ("aaa", "aa", r"not unique in the report \(2 matches\)"),
        ("alpha", "", "not found"),
        ("alpha", "x" * (DOCUMENT_TEXT_MAX + 1), "characters"),
    ],
    ids=["absent", "twice", "overlapping", "empty-on-text", "too-long"],
)
def test_edit_text_refuses_what_is_not_one_match(
    db: Session, access: Access, text: str, old: str, match: str
) -> None:
    doc = make(db, access, "R", text)

    with pytest.raises(UnprocessableError, match=match):
        reports.edit_text(db, access, doc, old, "x")

    assert text_of(db, access, doc) == text


def test_an_empty_old_writes_into_an_empty_report(db: Session, access: Access) -> None:
    doc = make(db, access, "R")

    reports.edit_text(db, access, doc, "", "# Start")

    assert text_of(db, access, doc) == "# Start"


def test_an_edit_that_grows_past_the_limit_is_refused(
    db: Session, access: Access
) -> None:
    doc = make(db, access, "R", "x" + "a" * (DOCUMENT_TEXT_MAX - 1))

    with pytest.raises(UnprocessableError, match="markdown"):
        reports.edit_text(db, access, doc, "x", "bb")

    assert len(text_of(db, access, doc)) == DOCUMENT_TEXT_MAX


def test_edit_text_needs_an_editor(db: Session, access: Access) -> None:
    doc = make(db, access, "R", "a")
    viewer = editor_access(access.project, access.user, ProjectRole.VIEWER)

    with pytest.raises(ForbiddenError):
        reports.edit_text(db, viewer, doc, "a", "b")


@pytest.mark.parametrize(
    ("markdown", "heading"),
    [
        ("# Title\n\ntext", "Title"),
        ("intro\n\n### Deep ###\n", "Deep"),
        ("```\n# not a heading\n```\n## Real", "Real"),
        ("````\n```\n# inside\n````\n## Real", "Real"),
        ("````\n```\n# inside\n````", None),
        ("```\n~~~\n# inside\n```\n## Real", "Real"),
        ("#nospace\n", None),
        ("# C#", "C#"),
        ("# a ##", "a"),
        ("# ###", "###"),
        ("#  \t\n## Real", "Real"),
        ("", None),
    ],
)
def test_first_heading(markdown: str, heading: str | None) -> None:
    assert reports.first_heading(markdown) == heading


def test_a_heading_of_blanks_is_read_in_linear_time() -> None:
    markdown = "# a" + " " * (DOCUMENT_TEXT_MAX - 4) + "b"
    assert reports.first_heading(markdown) == markdown[2:]
    assert best_cpu_ms(lambda: reports.first_heading(markdown)) < 50


def test_network_paths_lists_each_path_once_in_order(
    db: Session, access: Access
) -> None:
    one, two = uuid.uuid4(), uuid.uuid4()

    text = ':network{id="b.record"} :network{id="a.record"} :network{id="b.record"}'
    found = reports.network_paths(db, access.project.id, {one: text, two: ""})

    assert found == {one: ["b.record", "a.record"], two: []}


def _chart_on(path: str) -> ChartBody:
    return ChartBody(
        definition=parse_definition(
            {
                "source": "statistics",
                "form": "bar",
                "query": {"metric": "optimal_capacity"},
                "networks": [path],
            }
        )
    )


def test_network_paths_names_a_cited_charts_networks_at_the_cited_version(
    db: Session, access: Access
) -> None:
    chart = service.create(db, access, "chart", "C", _chart_on("old.record")).id
    service.save(db, access, chart, version=1, body=_chart_on("new.record"))
    report, pinned = uuid.uuid4(), uuid.uuid4()

    found = reports.network_paths(
        db,
        access.project.id,
        {
            report: cite_directive(f"chart:{chart}"),
            pinned: cite_directive(f"chart:{chart}@1"),
        },
    )

    assert found == {report: ["new.record"], pinned: ["old.record"]}


def test_network_paths_counts_a_network_board_item_but_no_folder_or_run_one(
    db: Session, access: Access
) -> None:
    report = uuid.uuid4()
    text = "\n".join(
        cite_directive(address)
        for address in (
            "inputs:data/costs#inputs/balance",
            "network:./results//a.record#results/balance-week",
            f"run:{uuid.uuid4()}#compare/capacity",
            f"chart:{uuid.uuid4()}",
            "network:b.record",
        )
    )

    found = reports.network_paths(db, access.project.id, {report: text})

    assert found == {report: ["results/a.record"]}
