"""Run config snapshot tests, covering the read service and the route that serves it.

The snapshot is read once at creation, and the content stays out of list payloads.
"""

import os
import uuid
from pathlib import Path

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.runs import router as runs_router
from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import (
    ComputeBackendRow,
    Project,
    Run,
    RunStatus,
    User,
)
from pypsa_app.backend.services.runs.config_snapshot import read_run_config
from tests.support.fifo import call_without_blocking
from tests.support.users import add_project

CONFIGFILE = "config/test/config.validator.yaml"
CONFIG_BODY = "run:\n  name: test\n"


# --- service seam ---------------------------------------------------------


def _project(tmp_path: Path, path: str, data: bytes) -> Project:
    (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / path).write_bytes(data)
    return Project(name="p", path=str(tmp_path))


def test_the_config_is_read_as_its_exact_text(tmp_path: Path) -> None:
    project = _project(tmp_path, CONFIGFILE, b"a: 1\r\n")

    assert read_run_config(project, CONFIGFILE) == "a: 1\r\n"


def test_without_a_configfile_there_is_no_text(tmp_path: Path) -> None:
    project = Project(name="p", path=str(tmp_path))

    assert read_run_config(project, None) is None


@pytest.mark.parametrize(
    ("path", "data"),
    [
        (".pypsa-app/sessions/s1/runs/r1/config.yaml", b"a: 1\n"),
        (".pypsa-app/runs/job-1/store-token", b"secret-bearer"),
        ("config/latin.yaml", b"a: 1  # \xe9\n"),
    ],
    ids=["app-config", "run-token", "non-utf8"],
)
def test_a_file_a_run_may_not_read_is_refused(
    tmp_path: Path, path: str, data: bytes
) -> None:
    project = _project(tmp_path, path, data)

    with pytest.raises(UnprocessableError, match=path):
        read_run_config(project, path)


def test_a_fifo_as_config_file_is_refused_at_once(tmp_path: Path) -> None:
    os.mkfifo(tmp_path / "config.yaml")
    project = Project(name="p", path=str(tmp_path))

    with pytest.raises(UnprocessableError, match=r"config\.yaml"):
        call_without_blocking(
            tmp_path / "config.yaml",
            lambda: read_run_config(project, "config.yaml"),
        )


@pytest.mark.parametrize(
    "path",
    [CONFIGFILE, "../secret.yaml", ".pypsa-app/../../secret.yaml"],
    ids=["missing", "escaping", "escaping-app-dir"],
)
def test_a_path_without_a_project_file_is_refused(tmp_path: Path, path: str) -> None:
    workdir = tmp_path / "wd"
    workdir.mkdir()
    (tmp_path / "secret.yaml").write_text("x: 1\n")
    project = Project(name="p", path=str(workdir))

    with pytest.raises(UnprocessableError, match="config file"):
        read_run_config(project, path)


def test_a_refusal_names_no_path_outside_the_project(tmp_path: Path) -> None:
    workdir = tmp_path / "wd"
    workdir.mkdir()
    project = Project(name="p", path=str(workdir))

    with pytest.raises(UnprocessableError) as refused:
        read_run_config(project, str(tmp_path / "secret.yaml"))

    assert "secret.yaml" in refused.value.detail
    assert str(tmp_path) not in refused.value.detail


# --- route seam -----------------------------------------------------------


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((runs_router, "/runs"),)


def _backend(db: Session) -> ComputeBackendRow:
    existing = db.scalar(select(ComputeBackendRow))
    if existing:
        return existing
    b = ComputeBackendRow(name="local", type="slurm-ssh")
    db.add(b)
    db.commit()
    return b


def _admin(db: Session) -> User:
    return db.scalar(select(User).where(User.username == "system"))


def _add_run(db: Session, project: Project, config_snapshot: str | None) -> Run:
    run = Run(
        id=uuid.uuid4(),
        backend_id=_backend(db).id,
        project_id=project.id,
        workflow="pypsa-eur",
        status=RunStatus.COMPLETED,
        config_snapshot=config_snapshot,
    )
    db.add(run)
    db.commit()
    return run


def test_config_endpoint_returns_the_snapshot_text(app: FastAPI, db: Session) -> None:
    run = _add_run(db, add_project(db, _admin(db)), CONFIG_BODY)

    res = TestClient(app).get(f"/runs/{run.id}/config")

    assert res.status_code == 200
    assert res.text == CONFIG_BODY
    assert res.headers["content-type"].startswith("text/plain")


def test_config_endpoint_404_for_a_legacy_run(app: FastAPI, db: Session) -> None:
    run = _add_run(db, add_project(db, _admin(db)), None)

    res = TestClient(app).get(f"/runs/{run.id}/config")

    assert res.status_code == 404


def test_config_endpoint_404_for_an_unknown_run(app: FastAPI) -> None:
    assert TestClient(app).get(f"/runs/{uuid.uuid4()}/config").status_code == 404


def test_has_config_snapshot_flag_in_responses(app: FastAPI, db: Session) -> None:
    project = add_project(db, _admin(db))
    with_snap = _add_run(db, project, CONFIG_BODY)
    without_snap = _add_run(db, project, None)
    client = TestClient(app)

    detail = client.get(f"/runs/{with_snap.id}").json()
    assert detail["has_config_snapshot"] is True
    # The content itself is never on the detail payload, only the flag.
    assert "config_snapshot" not in detail

    listed = {r["id"]: r for r in client.get("/runs/").json()["data"]}
    assert listed[str(with_snap.id)]["has_config_snapshot"] is True
    assert listed[str(without_snap.id)]["has_config_snapshot"] is False
    # List payloads never carry the snapshot content.
    assert "config_snapshot" not in listed[str(with_snap.id)]


def test_read_config_snapshot_404_without_a_snapshot() -> None:
    from pypsa_app.backend.errors import NotFoundError
    from pypsa_app.backend.services.runs.config_snapshot import read_config_snapshot

    with pytest.raises(NotFoundError, match="No config snapshot"):
        read_config_snapshot(Run(config_snapshot=None))
    assert read_config_snapshot(Run(config_snapshot="a: 1\n")) == "a: 1\n"
