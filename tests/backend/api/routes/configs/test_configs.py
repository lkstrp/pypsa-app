"""HTTP-seam tests for the config routes: one request per endpoint, then the
404 / 403 / 409 / 422 refusals."""

import uuid

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.models import Project, ProjectRole, User
from tests.support.users import add_member, add_user, authenticate_as


def _url(project: Project, *parts: object) -> str:
    return "/".join([f"/projects/{project.id}/configs", *map(str, parts)])


def _client(app: FastAPI, user: User) -> TestClient:
    authenticate_as(app, user)
    return TestClient(app)


def _create(client: TestClient, project: Project, name: str = "c", **body: object):
    return client.post(_url(project), json={"name": name, **body})


def _save(
    client: TestClient, project: Project, config_id: str, note: str | None = None
):
    return client.post(_url(project, config_id, "revisions"), json={"note": note})


def test_create_then_list(app: FastAPI, project: Project, owner: User) -> None:
    client = _client(app, owner)

    res = _create(client, project, "alpha")
    assert res.status_code == 201
    body = res.json()
    assert body["name"] == "alpha"
    assert body["base"] == {"kind": "workflow", "config_id": None, "name": None}
    assert body["change_set"] == []
    assert body["draft_version"] == 0
    assert body["newest_revision"] is None
    assert body["resolved"]["countries"] == ["DE", "FR"]

    res = client.get(_url(project))
    assert res.status_code == 200
    assert [c["name"] for c in res.json()["data"]] == ["alpha"]


def test_get_by_name_or_id(app: FastAPI, project: Project, owner: User) -> None:
    client = _client(app, owner)
    created = _create(client, project, "alpha").json()

    assert client.get(_url(project, created["id"])).json()["id"] == created["id"]
    assert client.get(_url(project, "alpha")).json()["id"] == created["id"]


def test_draft_set_and_unset_with_authorship(
    app: FastAPI, project: Project, owner: User
) -> None:
    client = _client(app, owner)
    config_id = _create(client, project).json()["id"]

    res = client.patch(
        _url(project, config_id, "draft"),
        json={
            "changes": [
                {"path": "solving.solver", "op": "set", "value": "highs"},
                {"path": "countries", "op": "unset"},
            ]
        },
    )

    assert res.status_code == 200
    body = res.json()
    assert body["draft_version"] == 1
    assert body["resolved"]["solving"]["solver"] == "highs"
    first, second = body["change_set"]
    assert first["path"] == "solving.solver"
    assert first["value"] == "highs"
    assert first["author_kind"] == "user"
    assert first["author_id"] == str(owner.id)
    assert first["author_name"] == owner.username
    assert second["op"] == "unset"


def test_save_and_read_revisions(app: FastAPI, project: Project, owner: User) -> None:
    client = _client(app, owner)
    config_id = _create(client, project).json()["id"]
    client.patch(
        _url(project, config_id, "draft"),
        json={"changes": [{"path": "countries", "op": "set", "value": ["DE"]}]},
    )

    res = _save(client, project, config_id, "first")
    assert res.status_code == 201
    assert res.json()["number"] == 1
    assert res.json()["note"] == "first"

    listed = client.get(_url(project, config_id, "revisions")).json()["data"]
    assert [r["number"] for r in listed] == [1]

    detail = client.get(_url(project, config_id, "revisions", 1)).json()
    assert detail["workflow_sha"] == "a" * 40
    assert detail["base_revision"] is None
    assert detail["author_name"] == owner.username
    assert detail["change_set"][0]["path"] == "countries"
    assert detail["resolved"]["countries"] == ["DE"]

    assert client.get(_url(project, config_id)).json()["newest_revision"] == 1


def test_create_based_on_a_config(app: FastAPI, project: Project, owner: User) -> None:
    client = _client(app, owner)
    base_id = _create(client, project, "base").json()["id"]
    _save(client, project, base_id)

    res = _create(client, project, "child", based_on="base")

    assert res.status_code == 201
    assert res.json()["base"] == {
        "kind": "config",
        "config_id": base_id,
        "name": "base",
    }


def test_rename(app: FastAPI, project: Project, owner: User) -> None:
    client = _client(app, owner)
    config_id = _create(client, project).json()["id"]

    res = client.patch(_url(project, config_id), json={"name": "renamed"})

    assert res.status_code == 200
    assert res.json()["name"] == "renamed"


def test_delete(app: FastAPI, project: Project, owner: User) -> None:
    client = _client(app, owner)
    config_id = _create(client, project).json()["id"]

    assert client.delete(_url(project, config_id)).status_code == 204
    assert client.get(_url(project, config_id)).status_code == 404


def test_unknown_config_revision_and_project_are_404(
    app: FastAPI, project: Project, owner: User
) -> None:
    client = _client(app, owner)
    config_id = _create(client, project).json()["id"]

    assert client.get(_url(project, uuid.uuid4())).status_code == 404
    assert client.get(_url(project, "nope")).status_code == 404
    assert client.get(_url(project, config_id, "revisions", 7)).status_code == 404
    assert client.get(f"/projects/{uuid.uuid4()}/configs").status_code == 404


def test_another_projects_config_is_404(
    app: FastAPI, db: Session, project: Project, owner: User
) -> None:
    from tests.support.users import add_project

    other = add_project(db, owner, name="other")
    client = _client(app, owner)
    config_id = _create(client, project).json()["id"]

    assert client.get(_url(other, config_id)).status_code == 404


def test_a_stranger_gets_404_and_a_viewer_cannot_write(
    app: FastAPI, db: Session, project: Project, owner: User
) -> None:
    config_id = _create(_client(app, owner), project).json()["id"]
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    stranger = add_user(db)

    assert _client(app, stranger).get(_url(project)).status_code == 404

    client = _client(app, viewer)
    assert client.get(_url(project, config_id)).status_code == 200
    assert _create(client, project, "x").status_code == 403
    assert client.patch(_url(project, config_id), json={"name": "x"}).status_code == 403
    assert client.delete(_url(project, config_id)).status_code == 403
    assert (
        client.patch(
            _url(project, config_id, "draft"), json={"changes": []}
        ).status_code
        == 403
    )
    assert _save(client, project, config_id).status_code == 403


def test_deleting_a_base_is_409(app: FastAPI, project: Project, owner: User) -> None:
    client = _client(app, owner)
    base_id = _create(client, project, "base").json()["id"]
    _save(client, project, base_id)
    _create(client, project, "child", based_on="base")

    assert client.delete(_url(project, base_id)).status_code == 409


def test_a_duplicate_name_is_409(app: FastAPI, project: Project, owner: User) -> None:
    client = _client(app, owner)
    _create(client, project, "dup")

    assert _create(client, project, "dup").status_code == 409


def test_bad_input_is_422(app: FastAPI, project: Project, owner: User) -> None:
    client = _client(app, owner)
    config_id = _create(client, project).json()["id"]

    assert _create(client, project, "a/b").status_code == 422
    assert _create(client, project, "x", based_on="missing").status_code == 422
    assert client.post(_url(project), json={}).status_code == 422
    bad_op = {"changes": [{"path": "a", "op": "drop"}]}
    assert (
        client.patch(_url(project, config_id, "draft"), json=bad_op).status_code == 422
    )
    bad_path = {"changes": [{"path": "a..b", "op": "set", "value": 1}]}
    assert (
        client.patch(_url(project, config_id, "draft"), json=bad_path).status_code
        == 422
    )


def test_set_without_a_value_is_422_but_null_is_allowed(
    app: FastAPI, project: Project, owner: User
) -> None:
    client = _client(app, owner)
    config_id = _create(client, project).json()["id"]
    url = _url(project, config_id, "draft")

    missing = {"changes": [{"path": "a", "op": "set"}]}
    assert client.patch(url, json=missing).status_code == 422
    explicit_null = {"changes": [{"path": "a", "op": "set", "value": None}]}
    assert client.patch(url, json=explicit_null).status_code == 200
