"""Run creation through the routes with a worker draining the queued job.

The route inserts the QUEUED row and its job, and `drain_jobs` runs the job body
the way a worker would. Registered projects run their working tree as-is.
"""

import os
import shutil
import uuid
from pathlib import Path

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.runs import router as runs_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    ComputeBackendRow,
    Project,
    Run,
    RunStatus,
    User,
)
from pypsa_app.backend.services.runs.status import TERMINAL_STATUSES
from tests.support.fakes.compute import install_in_process_backend
from tests.support.git import git, history_ref_of
from tests.support.jobs import drain_jobs
from tests.support.users import (
    admin_user,
)

JSON = {"Accept": "application/json"}


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((runs_router, "/runs"),)


def add_local_backend(app: FastAPI, db: Session) -> ComputeBackendRow:
    b = ComputeBackendRow(name="local", type="local", is_active=True)
    db.add(b)
    db.commit()
    return b


# --- HPC-backend creation: enqueues the run job -----------------------


# --- registered projects run the working tree as-is ----------------------


def registered_project(db: Session, owner: User, path: Path) -> Project:
    """A project whose workdir is the user's own checkout at ``path``."""
    path.mkdir(parents=True, exist_ok=True)
    git("init", "-q", "-b", "main", cwd=path)
    (path / "Snakefile").write_text("rule all:\n    shell: 'true'\n")
    git("add", ".", cwd=path)
    git("commit", "-q", "-m", "init", cwd=path)
    project = Project(name=path.name, path=str(path), workflow_sha="pinned")
    db.add(project)
    db.commit()
    return project


def _settled_run(run_id: uuid.UUID) -> Run:
    """Execute the queued run job, then read the settled row."""
    drain_jobs(kinds=("run",))
    with new_session() as session:
        row = session.get(Run, run_id)
        assert row is not None
        assert row.status in TERMINAL_STATUSES, f"run {run_id} never settled"
        session.expunge(row)
        return row


def test_registered_project_runs_its_directory_in_place(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run records the app's commit of the folder, moves no HEAD, and
    leaves the registration pin alone. The fake pixi installs the env but
    fails every run, so it ends FAILED after preparation, which is exactly the
    point where in-place state is written."""
    add_local_backend(app, db)
    install_in_process_backend()
    bindir = tmp_path / "bin"
    bindir.mkdir()
    shim = bindir / "pixi"
    shim.write_text('#!/bin/bash\n[ "$1" = "install" ] && exit 0\nexit 1\n')
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    repo = tmp_path / "study"
    project = registered_project(db, admin_user(db), repo)
    (repo / "pixi.lock").write_text("version: 6\n")
    git("add", "pixi.lock", cwd=repo)
    git("commit", "-q", "-m", "lock", cwd=repo)
    head = git("rev-parse", "HEAD", cwd=repo)
    (repo / "Snakefile").write_text("rule all:\n    shell: 'echo edited'\n")

    res = TestClient(app).post(
        "/runs/", headers=JSON, json={"project_id": str(project.id)}
    )

    assert res.status_code == 201, res.text
    # The run records the tree it ran, not a git URL it never had.
    assert res.json()["workflow"] == str(repo)
    row = _settled_run(uuid.UUID(res.json()["id"]))
    assert row.status is RunStatus.FAILED
    assert row.git_sha == git("rev-parse", history_ref_of(project.id), cwd=repo)
    assert git("rev-parse", "HEAD", cwd=repo) == head
    assert "edited" in (repo / "Snakefile").read_text()
    db.expire_all()
    assert db.get(Project, project.id).workflow_sha == "pinned"


def test_registered_project_with_a_vanished_directory_is_409(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    add_local_backend(app, db)
    repo = tmp_path / "study"
    project = registered_project(db, admin_user(db), repo)
    # Any reason the directory is gone yields the same 409.
    shutil.rmtree(repo)

    res = TestClient(app).post(
        "/runs/", headers=JSON, json={"project_id": str(project.id)}
    )

    assert res.status_code == 409
    assert "unavailable" in res.json()["detail"]
