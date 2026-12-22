"""Report CRUD and the rules that are easy to get wrong.

A report always lives in a project, and read/write access follows the caller's
role on it. VIEWER reads, EDITOR creates, saves, and deletes. The row is
the metadata, the markdown body and a concurrency token.
"""

import uuid
from datetime import UTC, timedelta

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete
from sqlalchemy.orm import Session

import pypsa_app.backend.services.reports.document as report_service
from pypsa_app.backend.api.routes.reports import router as reports_router
from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.models import (
    Project,
    ProjectRole,
    Report,
    User,
)
from pypsa_app.backend.schemas.report import REPORT_TEXT_MAX
from pypsa_app.backend.services.assistant.session_view import session_summaries
from pypsa_app.backend.services.projects.project import project_contents_response
from tests.support.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    authenticate_as,
    editor_access,
)


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((reports_router, "/reports"),)


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


def caller(db: Session) -> User:
    """The admin the app fixture authenticates as."""
    return admin_user(db)


@pytest.fixture
def project(db: Session) -> Project:
    """A project owned by the caller the app fixture authenticates as."""
    return add_project(db, caller(db))


def create(client: TestClient, project: Project, **body) -> dict:
    res = client.post(
        "/reports/",
        json={"name": "Overview", "project_id": str(project.id), **body},
    )
    assert res.status_code == 201, res.text
    return res.json()


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("markdown", "stored"),
    [("# Overview\nSome prose.", "# Overview\nSome prose."), (None, "")],
    ids=["with-body", "without-body"],
)
def test_create_stores_the_body_on_the_row(
    client: TestClient,
    db: Session,
    project: Project,
    markdown: str | None,
    stored: str,
) -> None:
    body = {} if markdown is None else {"markdown": markdown}
    report = create(client, project, **body)

    assert report["markdown"] == stored
    assert report["project_id"] == str(project.id)
    assert report["effective_role"] == "owner"

    row = db.get(Report, uuid.UUID(report["id"]))
    assert row is not None
    assert row.markdown == stored


@pytest.mark.parametrize(
    ("scenario", "status", "fragment"),
    [
        ("no-project", 422, "project_id"),
        ("unknown-project", 404, "Project not found"),
        ("no-role", 404, "Project not found"),
        ("viewer-only", 403, "editor role"),
    ],
)
def test_a_create_that_is_refused_answers_its_status(
    app: FastAPI,
    client: TestClient,
    db: Session,
    scenario: str,
    status: int,
    fragment: str,
) -> None:
    body: dict[str, str] = {"name": "Nope"}
    if scenario == "unknown-project":
        body["project_id"] = str(uuid.uuid4())
    elif scenario in {"no-role", "viewer-only"}:
        project = add_project(db, add_user(db))
        body["project_id"] = str(project.id)
        caller_user = add_user(db)
        if scenario == "viewer-only":
            add_member(db, project, caller_user, ProjectRole.VIEWER)
        authenticate_as(app, caller_user)

    res = client.post("/reports/", json=body)

    assert res.status_code == status, res.text
    assert fragment in res.text


# ---------------------------------------------------------------------------
# Read
# ---------------------------------------------------------------------------


def test_the_unscoped_list_shows_every_readable_report(
    app: FastAPI, client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    authenticate_as(app, owner)
    open_project = add_project(db, owner, instance_visible=True)
    public = create(client, open_project, markdown="# Body")
    create(client, add_project(db, owner))

    authenticate_as(app, add_user(db))
    res = client.get("/reports/")

    assert res.status_code == 200
    items = res.json()
    assert {r["id"] for r in items} == {public["id"]}
    assert all("markdown" not in item for item in items)


def test_a_stranger_cannot_read_a_report_in_a_private_project(
    app: FastAPI, client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    authenticate_as(app, owner)
    project = add_project(db, owner)
    report = create(client, project)
    assert client.get(f"/reports/{report['id']}").status_code == 200

    authenticate_as(app, add_user(db))
    assert client.get(f"/reports/{report['id']}").status_code == 404
    assert report["id"] not in {r["id"] for r in client.get("/reports/").json()}


def test_anyone_can_read_a_report_in_an_instance_visible_project(
    app: FastAPI, client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    authenticate_as(app, owner)
    open_project = add_project(db, owner, instance_visible=True)
    report = create(client, open_project)

    authenticate_as(app, add_user(db))
    assert client.get(f"/reports/{report['id']}").status_code == 200


@pytest.mark.parametrize("caller_role", ["viewer", "stranger"])
@pytest.mark.parametrize(
    ("method", "suffix", "body"),
    [
        ("put", "", {"name": "Hijacked"}),
        ("delete", "", None),
        ("post", "/append", {"markdown": "x"}),
    ],
)
def test_a_reader_without_the_editor_role_cannot_write(
    app: FastAPI,
    client: TestClient,
    db: Session,
    caller_role: str,
    method: str,
    suffix: str,
    body: dict | None,
) -> None:
    owner = add_user(db)
    project = add_project(db, owner, instance_visible=caller_role == "stranger")
    authenticate_as(app, owner)
    report = create(client, project, markdown="body")
    reader = add_user(db)
    if caller_role == "viewer":
        add_member(db, project, reader, ProjectRole.VIEWER)
    authenticate_as(app, reader)
    assert client.get(f"/reports/{report['id']}").status_code == 200
    if method == "put":
        body = {**(body or {}), "updated_at": report["updated_at"]}

    res = client.request(method, f"/reports/{report['id']}{suffix}", json=body)

    assert res.status_code == 403, res.text
    assert "editor role" in res.text
    row = db.get(Report, uuid.UUID(report["id"]))
    assert row is not None
    assert row.markdown == "body"
    assert row.name == "Overview"


def test_an_unknown_report_is_404(client: TestClient) -> None:
    assert client.get(f"/reports/{uuid.uuid4()}").status_code == 404


# ---------------------------------------------------------------------------
# Write
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("zone", ["", "+00:00"], ids=["naive-token", "aware-token"])
def test_a_save_carrying_the_current_token_wins(
    client: TestClient, db: Session, project: Project, zone: str
) -> None:
    """A client echoing the naive UTC token back with a zone must still match."""
    report = create(client, project, markdown="old")

    res = client.put(
        f"/reports/{report['id']}",
        json={
            "updated_at": f"{report['updated_at']}{zone}",
            "name": "Renamed",
            "markdown": "new body",
        },
    )

    assert res.status_code == 200, res.text
    saved = res.json()
    assert saved["name"] == "Renamed"
    assert saved["markdown"] == "new body"
    assert saved["updated_at"] != report["updated_at"]

    row = db.get(Report, uuid.UUID(report["id"]))
    assert row is not None
    assert row.markdown == "new body"


def _row(db: Session, project: Project) -> Report:
    created = report_service.create_report(db, editor_access(project), "R", "")
    row = report_service.load_report(db, created.id)
    assert row is not None
    return row


def test_lock_report_is_false_for_an_unknown_id_and_true_for_a_report(
    db: Session, project: Project
) -> None:
    report = _row(db, project)

    assert report_service.lock_report(db, report.id)
    assert not report_service.lock_report(db, uuid.uuid4())


def _delete_row_under(db: Session, report: Report) -> None:
    db.execute(delete(Report).where(Report.id == report.id))
    db.commit()


def test_a_save_on_a_report_deleted_under_it_is_not_found(
    db: Session, project: Project
) -> None:
    report = _row(db, project)
    token = report.updated_at
    _delete_row_under(db, report)

    with pytest.raises(NotFoundError):
        report_service.save_report(
            db, editor_access(project), report, expected=token, name="X", markdown=None
        )


def test_an_edit_on_a_report_deleted_under_it_is_not_found(
    db: Session, project: Project
) -> None:
    report = _row(db, project)
    _delete_row_under(db, report)

    with pytest.raises(NotFoundError):
        report_service.edit_report(db, editor_access(project), report, "", "text")


def test_is_current_matches_an_aware_token_and_rejects_a_stale_one(
    db: Session, project: Project
) -> None:
    report = _row(db, project)
    aware = report.updated_at.replace(tzinfo=UTC)
    stale = report.updated_at - timedelta(seconds=1)

    assert report_service.is_current(report, aware)
    assert not report_service.is_current(report, stale)


def test_a_save_on_a_stale_token_is_refused_and_hands_back_the_current_report(
    client: TestClient, db: Session, project: Project
) -> None:
    report = create(client, project, markdown="v0")
    stale = report["updated_at"]

    first = client.put(
        f"/reports/{report['id']}",
        json={"updated_at": stale, "name": "First", "markdown": "v1"},
    )
    assert first.status_code == 200

    second = client.put(
        f"/reports/{report['id']}", json={"updated_at": stale, "name": "Second"}
    )

    assert second.status_code == 409
    current = second.json()["report"]
    assert current["name"] == "First"
    assert current["markdown"] == "v1"
    assert current["updated_at"] == first.json()["updated_at"]
    assert second.json()["code"] == "report_conflict"


def test_save_and_edit_past_the_text_limit_are_unprocessable(
    db: Session, project: Project
) -> None:
    report = _row(db, project)
    access = editor_access(project)
    long = "x" * (REPORT_TEXT_MAX + 1)

    with pytest.raises(UnprocessableError, match="markdown must be 0 to 200000"):
        report_service.save_report(
            db, access, report, expected=report.updated_at, name=None, markdown=long
        )
    with pytest.raises(UnprocessableError, match="new_string"):
        report_service.edit_report(db, access, report, "", long)
    with pytest.raises(UnprocessableError, match="old_string"):
        report_service.edit_report(db, access, report, long, "x")


def test_an_edit_growing_the_body_past_the_text_limit_writes_nothing(
    db: Session, project: Project
) -> None:
    access = editor_access(project)
    body = "Q" + "x" * (REPORT_TEXT_MAX - 10)
    created = report_service.create_report(db, access, "R", body)
    report = report_service.load_report(db, created.id)
    assert report is not None
    before = report.updated_at

    with pytest.raises(UnprocessableError, match="markdown must be 0 to"):
        report_service.edit_report(db, access, report, "Q", "y" * 1000)

    db.expire_all()
    row = db.get(Report, created.id)
    assert row is not None
    assert row.markdown == body
    assert row.updated_at == before


def test_two_saves_in_the_same_second_get_distinct_tokens(
    client: TestClient, db: Session, project: Project
) -> None:
    """Sub-second fidelity is what makes updated_at usable as the token at all."""
    report = create(client, project)

    first = client.put(
        f"/reports/{report['id']}",
        json={"updated_at": report["updated_at"], "name": "A"},
    ).json()
    second = client.put(
        f"/reports/{report['id']}",
        json={"updated_at": first["updated_at"], "name": "B"},
    ).json()

    assert first["updated_at"] != report["updated_at"]
    assert second["updated_at"] != first["updated_at"]


def test_a_save_omitting_markdown_leaves_the_body_alone(
    client: TestClient, db: Session, project: Project
) -> None:
    report = create(client, project, markdown="kept")

    res = client.put(
        f"/reports/{report['id']}",
        json={"updated_at": report["updated_at"], "name": "Renamed"},
    )

    assert res.json()["markdown"] == "kept"


def test_a_save_cannot_move_a_report_between_projects(
    client: TestClient, db: Session, project: Project
) -> None:
    """project_id is absent from ReportUpdate, so a save cannot change it."""
    report = create(client, project)
    other = add_project(db, caller(db))

    res = client.put(
        f"/reports/{report['id']}",
        json={
            "updated_at": report["updated_at"],
            "name": "Renamed",
            "project_id": str(other.id),
        },
    )

    assert res.status_code == 200, res.text
    assert res.json()["project_id"] == str(project.id)


def test_the_report_list_filters_by_project(
    client: TestClient, db: Session, project: Project
) -> None:
    other = add_project(db, caller(db))
    create(client, project, name="Inside")
    create(client, other, name="Elsewhere")

    res = client.get(
        "/reports/",
        params={
            "filter_q": f'{{"type":"in","field":"project","values":["{project.id}"]}}'
        },
    )

    assert [r["name"] for r in res.json()] == ["Inside"]


def test_delete_leaves_no_report_row(
    client: TestClient, db: Session, project: Project
) -> None:
    report = create(client, project, markdown="bye")
    report_id = uuid.UUID(report["id"])

    assert client.delete(f"/reports/{report['id']}").status_code == 200

    assert client.get(f"/reports/{report['id']}").status_code == 404
    db.expire_all()
    assert db.get(Report, report_id) is None


@pytest.mark.parametrize(
    ("method", "suffix"),
    [
        ("post", "/run"),
        ("post", "/run/stop"),
        ("get", "/outputs"),
        ("delete", "/outputs"),
    ],
)
def test_the_cell_routes_are_gone(
    client: TestClient, project: Project, method: str, suffix: str
) -> None:
    report = create(client, project, markdown="```{python}\nprint(1)\n```")

    res = client.request(method, f"/reports/{report['id']}{suffix}")

    assert res.status_code == 404


# ---------------------------------------------------------------------------
# Append
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "text", "appended", "expected"),
    [
        ("", "hello", True, "hello"),
        ("intro\n\n\n", "more", True, "intro\n\nmore"),
        (
            "# Introduction\n\nResults follow.",
            "Intro",
            True,
            "# Introduction\n\nResults follow.\n\nIntro",
        ),
        ("::chart", "\n::chart  \n", False, "::chart"),
        ("a\n\n::chart\n\n\nb", "::chart", False, "a\n\n::chart\n\n\nb"),
    ],
    ids=[
        "empty-report",
        "after-prose",
        "substring-only",
        "repeated-block",
        "block-between-others",
    ],
)
def test_append_joins_new_blocks_and_skips_a_block_already_present(
    client: TestClient,
    project: Project,
    *,
    body: str,
    text: str,
    appended: bool,
    expected: str,
) -> None:
    report = create(client, project, markdown=body)

    res = client.post(f"/reports/{report['id']}/append", json={"markdown": text})

    assert res.status_code == 200
    assert res.json()["appended"] is appended
    assert res.json()["report"]["markdown"] == expected
    moved = res.json()["report"]["updated_at"] != report["updated_at"]
    assert moved is appended


def test_an_append_past_the_text_limit_is_422_and_writes_nothing(
    client: TestClient, db: Session, project: Project
) -> None:
    report = create(client, project, markdown="x" * (REPORT_TEXT_MAX - 1))

    res = client.post(f"/reports/{report['id']}/append", json={"markdown": "yy"})

    assert res.status_code == 422
    db.expire_all()
    row = db.get(Report, uuid.UUID(report["id"]))
    assert row is not None
    assert row.markdown == "x" * (REPORT_TEXT_MAX - 1)
    assert row.updated_at.isoformat() == report["updated_at"].removesuffix("Z")


def test_a_save_with_the_pre_append_token_conflicts(
    client: TestClient, project: Project
) -> None:
    report = create(client, project, markdown="v0")
    appended = client.post(f"/reports/{report['id']}/append", json={"markdown": "v1"})
    assert appended.status_code == 200

    res = client.put(
        f"/reports/{report['id']}",
        json={"updated_at": report["updated_at"], "markdown": "mine"},
    )

    assert res.status_code == 409
    assert res.json()["report"]["markdown"] == "v0\n\nv1"


# ---------------------------------------------------------------------------
# Slug
# ---------------------------------------------------------------------------


def test_a_same_name_gets_a_numbered_slug_within_a_project_only(
    client: TestClient, db: Session, project: Project
) -> None:
    first = create(client, project, name="Scenario notes")
    second = create(client, project, name="Scenario notes")
    elsewhere = create(client, add_project(db, caller(db)), name="Scenario notes")

    assert first["slug"] == "scenario-notes"
    assert second["slug"] == "scenario-notes-2"
    assert elsewhere["slug"] == "scenario-notes"


def test_a_rename_keeps_the_slug(client: TestClient, project: Project) -> None:
    report = create(client, project, name="Scenario notes")

    res = client.put(
        f"/reports/{report['id']}",
        json={"updated_at": report["updated_at"], "name": "Something else"},
    )

    assert res.status_code == 200, res.text
    assert res.json()["name"] == "Something else"
    assert res.json()["slug"] == "scenario-notes"


@pytest.mark.parametrize("name", ["", "a" * 256], ids=["empty", "too-long"])
def test_a_rename_outside_the_name_bounds_is_rejected(
    client: TestClient, project: Project, name: str
) -> None:
    report = create(client, project, name="Scenario notes")

    res = client.put(
        f"/reports/{report['id']}",
        json={"updated_at": report["updated_at"], "name": name},
    )

    assert res.status_code == 422, res.text
    assert client.get(f"/reports/{report['id']}").json()["name"] == "Scenario notes"


def test_the_list_and_project_contents_carry_the_slug(
    client: TestClient, db: Session, project: Project
) -> None:
    create(client, project, name="Scenario notes")

    listed = client.get("/reports/").json()
    contents = project_contents_response(
        db, project, caller(db), lambda sessions: session_summaries(db, sessions)
    )

    assert [r["slug"] for r in listed] == ["scenario-notes"]
    assert [r.slug for r in contents.reports] == ["scenario-notes"]


def test_a_punctuation_only_name_slugs_to_report(
    client: TestClient, project: Project
) -> None:
    assert create(client, project, name="!!! ???")["slug"] == "report"


def test_resolve_report_finds_by_slug_and_lists_candidates_when_missing(
    client: TestClient, db: Session, project: Project
) -> None:
    created = create(client, project, name="Scenario notes")
    create(client, project, name="Other")
    access = editor_access(project)

    found = report_service.resolve_report(db, access, "scenario-notes")
    assert str(found.id) == created["id"]

    with pytest.raises(report_service.ReportNotFoundError) as exc:
        report_service.resolve_report(db, access, "nope")
    assert [c["slug"] for c in exc.value.extras()["candidates"]] == [
        "other",
        "scenario-notes",
    ]
    assert "scenario-notes" in str(exc.value)
    assert [r.slug for r in report_service.project_reports(db, access)] == [
        "other",
        "scenario-notes",
    ]


@pytest.mark.parametrize("markdown", ["", "  \n "])
def test_a_blank_append_is_rejected(
    client: TestClient, project: Project, markdown: str
) -> None:
    report = create(client, project, markdown="text")

    res = client.post(f"/reports/{report['id']}/append", json={"markdown": markdown})

    assert res.status_code == 422


def _report_with(db: Session, project: Project, markdown: str) -> Report:
    created = report_service.create_report(db, editor_access(project), "R", markdown)
    report = report_service.load_report(db, created.id)
    assert report is not None
    return report


def _stored(db: Session, report: Report) -> str:
    db.expire_all()
    row = db.get(Report, report.id)
    assert row is not None
    return row.markdown


@pytest.mark.parametrize(
    ("markdown", "old", "new", "expected"),
    [
        ("alpha beta gamma", "beta", "delta", "alpha delta gamma"),
        ("", "", "first", "first"),
    ],
    ids=["unique-match", "empty-old-on-empty-report"],
)
def test_an_edit_rewrites_the_unique_match(
    db: Session, project: Project, markdown: str, old: str, new: str, expected: str
) -> None:
    report = _report_with(db, project, markdown)

    report_service.edit_report(db, editor_access(project), report, old, new)

    assert _stored(db, report) == expected


@pytest.mark.parametrize(
    ("markdown", "old", "error"),
    [
        ("alpha beta", "missing", "not found"),
        ("a b a", "a", r"not unique .*\(2 matches\)"),
        ("abc", "", "not found"),
        ("|---|---|", "|---|", "not unique"),
    ],
)
def test_an_edit_without_a_single_match_writes_nothing(
    db: Session, project: Project, markdown: str, old: str, error: str
) -> None:
    report = _report_with(db, project, markdown)

    with pytest.raises(UnprocessableError, match=error):
        report_service.edit_report(db, editor_access(project), report, old, "x")

    assert _stored(db, report) == markdown
