"""Downloading a project's git history as a bundle."""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.services.projects.source import ensure_source
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.paths import project_dir, rebuild_marker
from tests.support.git import clone_seeded, git
from tests.support.knowledge import FIXTURE_TREE, pin_model
from tests.support.settings import settings_override
from tests.support.template import MODEL, REPOSITORY, source_state
from tests.support.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    authenticate_as,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from fastapi import FastAPI
    from httpx import Response
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project


def _download(app: FastAPI, project: Project) -> Response:
    return TestClient(app).get(f"/projects/{project.id}/history/bundle")


def _header(res: Response) -> list[str]:
    assert res.status_code == 200, res.text
    return res.content.partition(b"\n\n")[0].decode().splitlines()


def _history_branch(app: FastAPI, project: Project) -> str | None:
    res = TestClient(app).get(f"/projects/{project.id}/workflow")
    return res.json()["history_branch"]


def _seeded(db: Session, tmp_path: Path) -> tuple[Project, Path]:
    project = add_project(db, admin_user(db), name="My Study")
    wd = clone_seeded(project, tmp_path, {"Snakefile": "rule all:\n"})
    project.workflow_sha = git("rev-parse", "HEAD", cwd=wd)
    db.commit()
    return project, wd


@pytest.fixture
def seeded(app: FastAPI, db: Session, tmp_path: Path) -> tuple[Project, Path]:
    return _seeded(db, tmp_path)


@pytest.fixture
def no_scratch_left() -> Iterator[None]:
    yield
    assert list(settings.scratch_path.glob("*")) == []


@pytest.mark.usefixtures("no_scratch_left")
def test_a_viewer_downloads_and_a_stranger_does_not(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    settings_override(mode="server", app={"data_dir": str(tmp_path / "data")})
    project, wd = _seeded(db, tmp_path)
    viewer = add_user(db)
    add_member(db, project, viewer)

    authenticate_as(app, viewer)
    res = _download(app, project)

    head = git("rev-parse", "HEAD", cwd=wd)
    assert _header(res) == [
        "# v2 git bundle",
        f"{head} refs/heads/pypsa-app/my-study",
    ]
    assert res.headers["content-type"] == "application/x-git-bundle"
    assert res.headers["content-disposition"] == (
        'attachment; filename="pypsa-app-my-study.bundle"'
    )
    assert res.headers["x-content-type-options"] == "nosniff"
    assert _history_branch(app, project) == "pypsa-app/my-study"

    authenticate_as(app, add_user(db))
    assert _download(app, project).status_code == 404


@pytest.mark.usefixtures("no_scratch_left")
@pytest.mark.parametrize("value", ["x", "bytes=999999999-"])
def test_a_range_header_is_ignored(
    app: FastAPI, seeded: tuple[Project, Path], value: str
) -> None:
    project, _wd = seeded
    res = TestClient(app).get(
        f"/projects/{project.id}/history/bundle", headers={"Range": value}
    )

    assert _header(res)[0] == "# v2 git bundle"
    assert res.headers["content-length"] == str(len(res.content))


@pytest.mark.usefixtures("no_scratch_left")
def test_a_project_without_a_checkout_or_a_commit_has_no_history(
    app: FastAPI, seeded: tuple[Project, Path]
) -> None:
    project, wd = seeded
    shutil.rmtree(wd)
    bare = _download(app, project)
    git("init", str(wd), cwd=wd.parent)
    unborn = _download(app, project)

    for res in (bare, unborn):
        assert res.status_code == 404
        assert res.json()["detail"] == "This project has no history"
    assert _history_branch(app, project) is None


@pytest.mark.usefixtures("no_scratch_left")
def test_a_project_whose_checkout_is_not_on_disk_is_not_ready(
    app: FastAPI, db: Session, seeded: tuple[Project, Path]
) -> None:
    project, wd = seeded
    project.snapshot_version = 1
    project.source_state = "filled"
    db.commit()
    shutil.rmtree(wd)

    res = _download(app, project)
    status = TestClient(app).get(f"/projects/{project.id}/workflow").json()

    assert res.status_code == 409
    assert "not on disk" in res.json()["detail"]
    assert status["history_branch"] is None
    assert status["error"] == res.json()["detail"]


@pytest.mark.usefixtures("no_scratch_left")
def test_a_half_rebuilt_project_is_not_ready(
    app: FastAPI, db: Session, seeded: tuple[Project, Path]
) -> None:
    project, wd = seeded
    project.snapshot_version = 1
    db.commit()
    rebuild_marker(wd).parent.mkdir(parents=True, exist_ok=True)
    rebuild_marker(wd).touch()

    res = _download(app, project)
    status = TestClient(app).get(f"/projects/{project.id}/workflow").json()

    assert res.status_code == 503
    assert status["status"] == "ready"
    assert status["history_branch"] is None
    assert status["error"] == res.json()["detail"]


def test_an_unfilled_project_has_no_history_yet_and_stays_unfilled(
    app: FastAPI, unfilled_env
) -> None:
    db, _user, project = unfilled_env

    res = _download(app, project)

    assert res.status_code == 404
    assert "has no history yet" in res.json()["detail"]
    assert source_state(db, project) == "unfilled"
    assert not (project_dir(project) / ".git").exists()
    assert _history_branch(app, project) is None
    assert list(settings.scratch_path.glob("*")) == []


def test_a_template_project_keeps_its_own_pin(
    app: FastAPI, unfilled_env, tmp_path: Path
) -> None:
    _db, _user, project = unfilled_env
    pin = project.workflow_sha
    ensure_source(project.id)
    pin_model(tmp_path / "knowledge", MODEL, REPOSITORY, "c" * 40)

    assert _header(_download(app, project))[1] == f"-{pin}"


@pytest.mark.parametrize("model", ["known", "elsewhere", "unregistered"])
def test_a_registered_folder_needs_the_models_pin_only_if_it_has_it(
    app: FastAPI, db: Session, tmp_path: Path, model: str
) -> None:
    folder = tmp_path / "folder"
    project = add_project(db, admin_user(db))
    project.path = str(folder)
    clone_seeded(project, tmp_path, {"Snakefile": "rule all:\n"})
    upstream = git("rev-parse", "HEAD", cwd=folder)
    git("commit", "--allow-empty", "-m", "mine", cwd=folder)
    project.workflow_sha = git("rev-parse", "HEAD", cwd=folder)
    project.model_id = "gone" if model == "unregistered" else MODEL
    db.commit()
    knowledge = tmp_path / "knowledge"
    shutil.copytree(FIXTURE_TREE, knowledge)
    pin = upstream if model == "known" else "c" * 40
    pin_model(knowledge, MODEL, REPOSITORY, pin)
    settings_override(app={"knowledge_dir": str(knowledge), "default_model": MODEL})

    header = _header(_download(app, project))

    needed = [line for line in header if line.startswith("-")]
    assert needed == ([f"-{upstream}"] if model == "known" else [])
