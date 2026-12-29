"""Project routes: create, read, update, delete and naming."""

import json
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    AgentSession,
    Document,
    Project,
    Run,
)
from pypsa_app.backend.services.projects.project import apply_generated_project_name
from pypsa_app.backend.workdir.paths import (
    project_dir,
)
from tests.backend.api.routes.projects.helpers import add_run, add_session
from tests.support.documents import add_report
from tests.support.networks import add_network
from tests.support.users import (
    add_project,
    admin_user,
)


def test_create_read_update_delete_a_project(app: FastAPI, db: Session) -> None:
    client = TestClient(app)

    created = client.post("/projects/", json={"name": "grid", "description": "d"})
    assert created.status_code == 201
    body = created.json()
    assert body["name"] == "grid"
    assert body["description"] == "d"
    assert body["instance_visible"] is False
    assert body["effective_role"] == "owner"
    assert body["via_admin"] is False
    assert body["name_is_default"] is False
    project_id = body["id"]

    fetched = client.get(f"/projects/{project_id}")
    assert fetched.status_code == 200
    assert fetched.json()["name"] == "grid"

    patched = client.patch(
        f"/projects/{project_id}", json={"name": "grid2", "instance_visible": True}
    )
    assert patched.status_code == 200
    assert patched.json()["name"] == "grid2"
    assert patched.json()["instance_visible"] is True

    deleted = client.delete(f"/projects/{project_id}")
    assert deleted.status_code == 200
    assert client.get(f"/projects/{project_id}").status_code == 404


def test_create_leaves_an_app_dir_with_no_workflow(app: FastAPI, db: Session) -> None:
    """A provisioned project's `.pypsa-app/` container exists the moment the row
    does, with no workflow needed, so the assistant's artifacts work before any
    workflow is filled.
    """
    client = TestClient(app)

    created = client.post("/projects/", json={"name": "grid"})
    assert created.status_code == 201
    project_id = created.json()["id"]

    workdir = project_dir(db.get(Project, uuid.UUID(project_id)))
    app_dir = workdir / ".pypsa-app"
    assert app_dir.is_dir()
    identity = app_dir / "project.json"
    assert identity.is_file()
    assert json.loads(identity.read_text())["project_id"] == project_id

    assert not (workdir / ".git").exists()
    status = client.get(f"/projects/{project_id}/workflow")
    assert status.status_code == 200
    assert status.json()["status"] == "absent"
    assert status.json()["workflow_url"] is None
    assert status.json()["workflow_sha"] is None


def test_an_empty_or_blank_project_name_is_refused(app: FastAPI, db: Session) -> None:
    client = TestClient(app)
    project = add_project(db, admin_user(db))

    for method, path in (("POST", "/projects/"), ("PATCH", f"/projects/{project.id}")):
        for name, fragment in (
            ("", "at least 1 character"),
            ("   ", "name must not be blank"),
        ):
            res = client.request(method, path, json={"name": name})

            assert res.status_code == 422, (method, name)
            assert fragment in res.text


def test_a_name_with_surrounding_spaces_is_kept_as_given(app: FastAPI) -> None:
    client = TestClient(app)
    created = client.post("/projects/", json={"name": " grid "})
    assert created.status_code == 201
    assert created.json()["name"] == " grid "


def test_create_with_no_name_takes_the_lowest_free_untitled_number(
    app: FastAPI, db: Session
) -> None:
    """The lowest free N, not max+1, so deleting "Untitled project 1" makes a
    later create take that number again rather than skip to 3."""
    admin_user(db)
    client = TestClient(app)

    first = client.post("/projects/", json={})
    second = client.post("/projects/", json={})
    client.delete(f"/projects/{first.json()['id']}")
    third = client.post("/projects/", json={})

    assert [r.status_code for r in (first, second, third)] == [201, 201, 201]
    assert first.json()["name"] == "Untitled project 1"
    assert first.json()["name_is_default"] is True
    assert second.json()["name"] == "Untitled project 2"
    assert third.json()["name"] == "Untitled project 1"


def test_apply_generated_project_name_writes_and_clears_the_flag(
    app: FastAPI, db: Session
) -> None:
    admin_user(db)
    client = TestClient(app)
    created = client.post("/projects/", json={}).json()
    project = db.get(Project, uuid.UUID(created["id"]))
    prior_updated_at = project.updated_at

    result = apply_generated_project_name(db, project.id, "  A   generated   name  ")

    assert result == "A generated name"
    db.refresh(project)
    assert project.name == "A generated name"
    assert project.name_is_default is False
    assert project.updated_at == prior_updated_at


def test_apply_generated_project_name_loses_to_a_rename_in_flight(
    app: FastAPI, db: Session
) -> None:
    """The flag is re-read at write time, so a rename that lands while a
    naming call is still in flight wins over the generated name."""
    client = TestClient(app)
    admin_user(db)
    created = client.post("/projects/", json={}).json()
    project = db.get(Project, uuid.UUID(created["id"]))
    patched = client.patch(
        f"/projects/{created['id']}", json={"name": "renamed by user"}
    )
    assert patched.status_code == 200
    assert patched.json()["name_is_default"] is False
    # The patch above committed through the route's own session; expire this
    # session's cached copy so the guard's `db.get` re-reads the fresh row.
    db.expire_all()

    result = apply_generated_project_name(db, project.id, "A generated name")

    assert result is None
    db.refresh(project)
    assert project.name == "renamed by user"


@pytest.mark.parametrize(
    ("body", "description"),
    [({"description": None}, None), ({"name": "renamed"}, "notes")],
    ids=["explicit-null-clears", "absent-leaves-alone"],
)
def test_patch_description_follows_the_body(
    app: FastAPI, db: Session, body: dict[str, object], description: str | None
) -> None:
    client = TestClient(app)
    project = add_project(db, admin_user(db))
    project.description = "notes"
    db.commit()

    patched = client.patch(f"/projects/{project.id}", json=body)

    assert patched.status_code == 200
    assert patched.json()["description"] == description


def test_delete_takes_the_whole_project_with_it_and_nothing_else(
    app: FastAPI, db: Session
) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    network = add_network(project)
    run = add_run(db, project)
    report = add_report(db, project)
    session = add_session(db, owner, project)
    network_record = project_dir(project) / network
    project_workdir = project_dir(project)
    project_workdir.mkdir(parents=True, exist_ok=True)
    run_id, report_id = run.id, report.id
    session_id, project_id = session.id, project.id
    other = add_project(db, owner, name="other")
    elsewhere = add_network(other, name="elsewhere")
    loose_run = add_run(db, other)
    loose_report = add_report(db, other)
    loose_session = add_session(db, owner, other)

    res = TestClient(app).delete(f"/projects/{project_id}")

    assert res.status_code == 200
    with new_session() as fresh:
        assert fresh.get(Run, run_id) is None
        assert fresh.get(Document, report_id) is None
        assert fresh.get(AgentSession, session_id) is None
        assert fresh.get(Project, project_id) is None
        assert fresh.get(Run, loose_run.id) is not None
        assert fresh.get(Document, loose_report.id) is not None
        assert fresh.get(AgentSession, loose_session.id) is not None
        assert fresh.get(Project, other.id) is not None
    assert not network_record.exists()
    assert not project_workdir.exists()
    assert (project_dir(other) / elsewhere).is_dir()


def test_a_description_is_stored_at_the_limit_and_refused_over_it(
    app: FastAPI, db: Session
) -> None:
    client = TestClient(app)

    created = client.post("/projects/", json={"description": "d" * 4000})
    assert created.status_code == 201, created.text
    project_id = created.json()["id"]
    patched = client.patch(f"/projects/{project_id}", json={"description": "e" * 4000})
    assert patched.status_code == 200, patched.text
    assert client.get(f"/projects/{project_id}").json()["description"] == "e" * 4000

    assert (
        client.post("/projects/", json={"description": "d" * 4001}).status_code == 422
    )
    refused = client.patch(f"/projects/{project_id}", json={"description": "f" * 4001})
    assert refused.status_code == 422
    assert client.get(f"/projects/{project_id}").json()["description"] == "e" * 4000


def test_an_overlong_model_id_is_refused_by_length(app: FastAPI, db: Session) -> None:
    res = TestClient(app).post("/projects/", json={"model": "m" * 256})

    assert res.status_code == 422
    assert res.json()["detail"][0]["type"] == "string_too_long"
