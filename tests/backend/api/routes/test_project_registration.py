"""Registering a user-owned checkout as a project, and browsing for one.

The local-mode entry point, the app adopts an existing workflow checkout
without copying or checking anything out.
"""

from __future__ import annotations

import json
import shutil
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from pypsa_app.backend.api.routes.project_networks import (
    router as project_networks_router,
)
from pypsa_app.backend.api.routes.projects import local_router
from pypsa_app.backend.api.routes.projects import router as projects_router
from pypsa_app.backend.models import Project, User
from pypsa_app.backend.services.projects.local import register_project_dir
from pypsa_app.backend.services.projects.project import current_workflow
from tests.support.git import git
from tests.support.jobs import drain_jobs
from tests.support.networks import check_by_study
from tests.support.settings import data_dir_apart
from tests.support.waiting import wait_for

if TYPE_CHECKING:
    from fastapi import APIRouter, FastAPI
    from sqlalchemy.orm import Session


@pytest.fixture
def settings_overrides(tmp_path_factory: pytest.TempPathFactory) -> dict[str, object]:
    # Apart from `tmp_path`, as nothing around the data folder registers.
    return {"app": data_dir_apart(tmp_path_factory)}


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    # Local router first, matching main._include_routers, so /browse isn't
    # swallowed by GET /{project_id}.
    return (
        (local_router, "/projects"),
        (projects_router, "/projects"),
        (project_networks_router, "/projects"),
    )


def make_repo(path: Path, origin: str | None = None) -> Path:
    """A checkout with one commit, optionally carrying an origin remote."""
    path.mkdir(parents=True, exist_ok=True)
    git("init", "-q", "-b", "main", cwd=path)
    (path / "Snakefile").write_text("rule all:\n    shell: 'echo hi'\n")
    git("add", ".", cwd=path)
    git("commit", "-q", "-m", "init", cwd=path)
    if origin is not None:
        git("remote", "add", "origin", origin, cwd=path)
    return path


def head_of(path: Path) -> str:
    return git("rev-parse", "HEAD", cwd=path)


def identity_of(path: Path) -> dict:
    return json.loads((path / ".pypsa-app" / "project.json").read_text())


def system_user(db: Session) -> User:
    return db.scalar(select(User).where(User.username == "system"))


# --- registering a directory ---------------------------------------------


def networks_of(client: TestClient, project_id: str) -> dict[str, dict]:
    res = client.get(f"/projects/{project_id}/networks")
    assert res.status_code == 200, res.text
    return {entry["path"]: entry for entry in res.json()["data"]}


def test_register_surfaces_the_directorys_networks(
    app: FastAPI, tmp_path: Path, nc_file: Path, db: Session
) -> None:
    repo = make_repo(tmp_path / "my-study")
    (repo / "results").mkdir()
    shutil.copy(nc_file, repo / "results" / "net.nc")
    client = TestClient(app)

    res = client.post("/projects/register", json={"path": str(repo)})

    assert res.status_code == 201, res.text
    project_id = res.json()["id"]
    check_by_study(db, db.get(Project, uuid.UUID(project_id)), "results/net.nc")

    def converted() -> dict | None:
        drain_jobs(kinds=("reconcile",))
        entry = networks_of(client, project_id).get("results/net.record")
        return entry if entry and entry["state"] == "ready" else None

    entry = wait_for(
        converted, timeout=60, interval=0.3, message="network never converted"
    )
    assert entry["origin"] == "converted"
    assert (repo / "results" / "net.nc").read_bytes() == nc_file.read_bytes()
    # The record stays out of the user's git status.
    assert ".record" not in git("status", "--porcelain", cwd=repo)

    res = client.delete(f"/projects/{project_id}")

    assert res.status_code == 200, res.text
    assert (repo / "results" / "net.record").is_dir()
    assert (repo / "results" / "net.nc").exists()


def test_register_adopts_the_directory_as_a_project(
    app: FastAPI, tmp_path: Path
) -> None:
    repo = make_repo(tmp_path / "my-study", origin="git@github.com:me/study.git")
    client = TestClient(app)

    res = client.post("/projects/register", json={"path": str(repo)})

    assert res.status_code == 201, res.text
    body = res.json()
    assert body["name"] == "my-study"
    assert body["name_is_default"] is False
    assert body["path"] == str(repo)
    assert body["path_missing"] is False
    status = client.get(f"/projects/{body['id']}/workflow").json()
    assert status["workflow_sha"] == head_of(repo)
    # Informational only, so a non-http remote is kept rather than refused.
    assert status["workflow_url"] == "git@github.com:me/study.git"


def test_register_stamps_the_identity_file_and_the_git_exclude_once(
    app: FastAPI, tmp_path: Path
) -> None:
    repo = make_repo(tmp_path / "study")
    client = TestClient(app)

    res = client.post("/projects/register", json={"path": str(repo)})
    client.post("/projects/register", json={"path": str(repo)})

    project_id = res.json()["id"]
    assert identity_of(repo) == {"project_id": project_id}
    exclude = (repo / ".git" / "info" / "exclude").read_text()
    assert exclude.splitlines().count(".pypsa-app/") == 1


def test_reregistering_a_moved_directory_reattaches_the_same_project(
    app: FastAPI, tmp_path: Path, db: Session
) -> None:
    repo = make_repo(tmp_path / "study")
    client = TestClient(app)
    first = client.post("/projects/register", json={"path": str(repo)}).json()

    moved = tmp_path / "moved" / "study"
    moved.parent.mkdir()
    shutil.move(str(repo), str(moved))
    res = client.post("/projects/register", json={"path": str(moved)})

    assert res.status_code == 201, res.text
    assert res.json()["id"] == first["id"]
    assert res.json()["path"] == str(moved)
    assert len(db.scalars(select(Project)).all()) == 1


def test_reregistering_a_known_path_reattaches_the_same_project(
    app: FastAPI, tmp_path: Path, db: Session
) -> None:
    """Deleted and registered again: the row survives, its stamp does not."""
    repo = make_repo(tmp_path / "study")
    client = TestClient(app)
    first = client.post("/projects/register", json={"path": str(repo)}).json()
    shutil.rmtree(repo)
    make_repo(tmp_path / "study", origin="https://example.com/again.git")

    res = client.post("/projects/register", json={"path": str(repo)})

    assert res.status_code == 201, res.text
    assert res.json()["id"] == first["id"]
    assert identity_of(repo) == {"project_id": first["id"]}
    assert len(db.scalars(select(Project)).all()) == 1
    project = db.get(Project, uuid.UUID(first["id"]))
    assert current_workflow(project) == (
        "https://example.com/again.git",
        head_of(repo),
    )


def test_an_identity_the_database_lost_is_kept(
    app: FastAPI, tmp_path: Path, db: Session
) -> None:
    repo = make_repo(tmp_path / "study")
    client = TestClient(app)
    first = client.post("/projects/register", json={"path": str(repo)}).json()
    # The row is gone but the directory still claims it, e.g. a wiped database.
    db.delete(db.get(Project, uuid.UUID(first["id"])))
    db.commit()

    res = client.post("/projects/register", json={"path": str(repo)})

    assert res.status_code == 201, res.text
    assert res.json()["id"] == first["id"]
    assert identity_of(repo) == {"project_id": first["id"]}


def test_a_plain_folder_registers_without_a_further_question(
    app: FastAPI, tmp_path: Path
) -> None:
    (tmp_path / "plain").mkdir()

    res = TestClient(app).post(
        "/projects/register", json={"path": str(tmp_path / "plain")}
    )

    assert res.status_code == 201, res.text
    assert not (tmp_path / "plain" / ".git").exists()


def test_only_an_absolute_path_to_an_allowed_directory_registers(
    app: FastAPI, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "file").write_text("x")
    client = TestClient(app)

    for path, status, fragment in (
        (str(tmp_path / "home"), 422, "home folder"),
        (str(tmp_path / "missing"), 404, "directory not found"),
        (str(tmp_path / "file"), 404, "directory not found"),
        ("study", 422, "absolute"),
    ):
        res = client.post("/projects/register", json={"path": path})

        assert res.status_code == status, res.text
        assert fragment in res.json()["detail"]
        assert str(tmp_path) not in res.json()["detail"]


def test_path_missing_flips_once_the_directory_is_gone(
    app: FastAPI, tmp_path: Path
) -> None:
    repo = make_repo(tmp_path / "study")
    client = TestClient(app)
    project_id = client.post("/projects/register", json={"path": str(repo)}).json()[
        "id"
    ]

    shutil.move(str(repo), str(tmp_path / "elsewhere"))

    body = client.get(f"/projects/{project_id}").json()
    assert body["path"] == str(repo)
    assert body["path_missing"] is True


def test_deleting_a_registered_project_leaves_the_directory_alone(
    app: FastAPI, tmp_path: Path, db: Session
) -> None:
    repo = make_repo(tmp_path / "study")
    client = TestClient(app)
    project_id = client.post("/projects/register", json={"path": str(repo)}).json()[
        "id"
    ]

    res = client.delete(f"/projects/{project_id}")

    assert res.status_code == 200, res.text
    assert res.json()["message"] == "Project unregistered"
    assert db.get(Project, uuid.UUID(project_id)) is None
    assert (repo / "Snakefile").is_file()
    assert not (repo / ".pypsa-app").exists()


# --- browsing the filesystem ---------------------------------------------


def test_browse_lists_folders_and_network_files(app: FastAPI, tmp_path: Path) -> None:
    root = tmp_path / "home"
    make_repo(root / "study")
    (root / "notes").mkdir(parents=True)
    (root / ".hidden").mkdir()
    for name in ("readme.txt", "other.csv", "net.nc", "NET.NC", "net.h5", "net.xlsx"):
        (root / name).write_text("x")

    body = TestClient(app).get("/projects/browse", params={"path": str(root)}).json()

    assert body["path"] == str(root)
    assert body["parent"] == str(tmp_path)
    by_name = {entry["name"]: entry for entry in body["entries"]}
    assert set(by_name) == {"study", "notes", "net.nc", "NET.NC"}
    assert by_name["study"]["path"] == str(root / "study")
    assert {n: (e["kind"], e["is_git_repo"]) for n, e in by_name.items()} == {
        "study": ("dir", True),
        "notes": ("dir", False),
        "net.nc": ("file", False),
        "NET.NC": ("file", False),
    }


def test_browse_defaults_to_the_working_directory(
    app: FastAPI, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "cwd"
    (root / "sub").mkdir(parents=True)
    monkeypatch.setattr(Path, "cwd", lambda: root)
    client = TestClient(app)

    body = client.get("/projects/browse").json()

    assert body["path"] == str(root)
    assert [e["name"] for e in body["entries"]] == ["sub"]


# --- the service, directly ------------------------------------------------


def test_register_project_dir_returns_the_row_for_a_repo_without_a_remote(
    app: FastAPI, tmp_path: Path, db: Session
) -> None:
    repo = make_repo(tmp_path / "study")

    project = register_project_dir(db, repo, system_user(db))

    assert current_workflow(project) == (None, head_of(repo))


def test_first_registration_stamps_the_identity_through_create_project(
    app: FastAPI, tmp_path: Path, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.services.projects import project as project_service

    stamped: list[uuid.UUID] = []
    real = project_service.write_project_identity

    def spy(project: Project) -> None:
        stamped.append(project.id)
        real(project)

    monkeypatch.setattr(project_service, "write_project_identity", spy)
    repo = make_repo(tmp_path / "study")

    project = register_project_dir(db, repo, system_user(db))

    assert stamped == [project.id]
    assert identity_of(repo) == {"project_id": str(project.id)}


@pytest.mark.parametrize("route", ["/projects/open-file", "/projects/register"])
def test_a_local_path_over_4096_characters_is_refused_by_length(
    app: FastAPI, route: str
) -> None:
    res = TestClient(app).post(route, json={"path": "/" + "p" * 4096})

    assert res.status_code == 422
    assert res.json()["detail"][0]["type"] == "string_too_long"
