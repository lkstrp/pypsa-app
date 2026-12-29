"""Project routes: the /contents listing."""

from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.models import (
    Document,
    Project,
    utcnow,
)
from pypsa_app.backend.schemas.charts import StatisticsChart
from pypsa_app.backend.schemas.directive import chart_directive
from pypsa_app.backend.schemas.documents import ReportDocumentResponse
from tests.backend.api.routes.projects.helpers import add_run, add_session
from tests.support.documents import add_report
from tests.support.statements import captured_statements
from tests.support.users import (
    add_project,
    add_user,
    admin_user,
    authenticate_as,
)


def test_contents_lists_runs_reports_and_sessions_newest_first(
    app: FastAPI, db: Session
) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    other = add_project(db, owner, name="other")
    older_run = add_run(db, project, workflow="older-wf")
    older_run.created_at = utcnow() - timedelta(minutes=10)
    older_report = add_report(db, project, name="older-rep")
    db.get(Document, older_report.id).created_at = utcnow() - timedelta(minutes=10)
    db.commit()
    run = add_run(db, project, workflow="in-wf")
    report = add_report(db, project, name="in-rep")
    session = add_session(db, owner, project, name="in-sess")
    add_run(db, other, workflow="other-wf")

    res = TestClient(app).get(f"/projects/{project.id}/contents")

    assert res.status_code == 200
    body = res.json()
    assert "networks" not in body
    assert [r["id"] for r in body["runs"]] == [str(run.id), str(older_run.id)]
    run_body = body["runs"][0]
    assert run_body["created_at"]
    assert {k: v for k, v in run_body.items() if k != "created_at"} == {
        "id": str(run.id),
        "workflow": "in-wf",
        "configfile": None,
        "status": "QUEUED",
    }
    assert [r["id"] for r in body["reports"]] == [str(report.id), str(older_report.id)]
    report_body = body["reports"][0]
    assert report_body["created_at"]
    assert report_body["updated_at"]
    assert {
        k: v for k, v in report_body.items() if k not in {"created_at", "updated_at"}
    } == {
        "id": str(report.id),
        "name": "in-rep",
        "slug": report.slug,
        "network_paths": [],
    }
    assert [(x["id"], x["name"], x["project_id"]) for x in body["sessions"]] == [
        (str(session.id), "in-sess", str(project.id))
    ]
    assert "monitors" not in body["sessions"][0]


@pytest.mark.parametrize(
    ("viewer", "names", "others"),
    [("owner", ["private-chat"], 2), ("member", ["theirs-1", "theirs-2"], 1)],
)
def test_contents_names_only_the_callers_sessions_and_counts_the_rest(
    app: FastAPI, db: Session, viewer: str, names: list[str], others: int
) -> None:
    owner = add_user(db)
    member = add_user(db)
    project = add_project(db, owner, instance_visible=True)
    add_session(db, owner, project, name="private-chat")
    add_session(db, member, project, name="theirs-1")
    add_session(db, member, project, name="theirs-2")
    authenticate_as(app, owner if viewer == "owner" else member)

    res = TestClient(app).get(f"/projects/{project.id}/contents")

    assert res.status_code == 200
    body = res.json()
    assert sorted(x["name"] for x in body["sessions"]) == names
    assert body["other_session_count"] == others


def _chart(networks: list[str]) -> str:
    return chart_directive(
        StatisticsChart.model_validate(
            {
                "source": "statistics",
                "form": "bar",
                "query": {"metric": "optimal_capacity"},
                "networks": networks,
            }
        )
    )


def _report_with(db: Session, project: Project, body: str) -> ReportDocumentResponse:
    return add_report(db, project, markdown=body)


def _contents(app: FastAPI, project: Project) -> dict:
    res = TestClient(app).get(f"/projects/{project.id}/contents")
    assert res.status_code == 200
    return res.json()


def test_contents_name_the_networks_each_report_shows(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    shown = {
        str(_report_with(db, project, markdown).id): paths
        for markdown, paths in REPORT_NETWORKS
    }

    listed = {r["id"]: r["network_paths"] for r in _contents(app, project)["reports"]}

    assert listed == shown


# Chart networks in order, inline refs, a union, malformed directives, json
# punctuation, a record that is gone, plain prose and document order.
REPORT_NETWORKS: list[tuple[str, list[str]]] = [
    (
        _chart(["networks/b.record", "networks/a.record"]) + "\n",
        ["networks/b.record", "networks/a.record"],
    ),
    ('See :network{id="networks/a.record"} here.', ["networks/a.record"]),
    (
        (
            f"{_chart(['a.record'])}\n\n"
            ':network{id="a.record"} and :network{id="b.record"} '
            ':network{id="b.record"}\n'
        ),
        ["a.record", "b.record"],
    ),
    (
        (
            "::chart{source=\"statistics\" networks='not json'}\n\n"
            '::chart{source="statistics" networks=\'{"a":1}\'}\n\n'
            '::chart{source="statistics"}\n\n'
            f"{_chart(['ok.record'])}\n"
        ),
        ["ok.record"],
    ),
    (_chart(["networks/it's, {odd}.record"]) + "\n", ["networks/it's, {odd}.record"]),
    (':network{id="gone.record"}', ["gone.record"]),
    ("just prose\n", []),
    (
        f':network{{id="inline.record"}}\n\n{_chart(["figured.record"])}\n',
        ["inline.record", "figured.record"],
    ),
]


def test_contents_leaves_the_run_arguments_unread(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)

    with captured_statements() as statements:
        res = TestClient(app).get(f"/projects/{project.id}/contents")

    assert [r["id"] for r in res.json()["runs"]] == [str(run.id)]
    assert statements.touching("snakemake_args") == []
