"""Run config snapshot tests, covering the fetch service and the route that serves it.

The snapshot is captured once at creation. The service never raises into the
creation path, and the content itself stays out of list payloads.
"""

import uuid
from pathlib import Path

import httpx
import pytest
import respx
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.runs import router as runs_router
from pypsa_app.backend.models import (
    ComputeBackendRow,
    Project,
    Run,
    RunStatus,
    User,
)
from pypsa_app.backend.services.runs.config_snapshot import (
    capture_config_snapshot,
    fetch_config_snapshot,
)
from tests.support.users import add_project

WORKFLOW = "https://github.com/PyPSA/pypsa-eur"
CONFIGFILE = "config/test/config.validator.yaml"
RAW_URL = (
    "https://raw.githubusercontent.com/PyPSA/pypsa-eur/HEAD/"
    "config/test/config.validator.yaml"
)
CONFIG_BODY = "run:\n  name: test\n"


# --- service seam ---------------------------------------------------------


@respx.mock
def test_fetch_returns_content_for_github_url() -> None:
    respx.get(RAW_URL).mock(return_value=httpx.Response(200, text=CONFIG_BODY))

    assert fetch_config_snapshot(WORKFLOW, CONFIGFILE, None) == CONFIG_BODY


@respx.mock
def test_fetch_uses_the_given_ref() -> None:
    ref_url = (
        "https://raw.githubusercontent.com/PyPSA/pypsa-eur/v1.0/"
        "config/test/config.validator.yaml"
    )
    respx.get(ref_url).mock(return_value=httpx.Response(200, text=CONFIG_BODY))

    assert fetch_config_snapshot(WORKFLOW, CONFIGFILE, "v1.0") == CONFIG_BODY


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(httpx.Response(404, text="nope"), id="404"),
        pytest.param(httpx.TimeoutException("slow"), id="timeout"),
    ],
)
@respx.mock
def test_fetch_returns_none_when_the_download_fails(
    failure: httpx.Response | Exception,
) -> None:
    if isinstance(failure, Exception):
        respx.get(RAW_URL).mock(side_effect=failure)
    else:
        respx.get(RAW_URL).mock(return_value=failure)

    assert fetch_config_snapshot(WORKFLOW, CONFIGFILE, None) is None


@pytest.mark.parametrize(
    ("workflow", "configfile"),
    [
        pytest.param("https://gitlab.com/foo/bar", CONFIGFILE, id="non-github-host"),
        pytest.param(WORKFLOW, None, id="no-configfile"),
    ],
)
def test_fetch_returns_none_when_there_is_nothing_to_fetch(
    workflow: str, configfile: str | None
) -> None:
    assert fetch_config_snapshot(workflow, configfile, None) is None


APP_CONFIGFILE = ".pypsa-app/sessions/s1/runs/r1/config.yaml"


def test_capture_reads_an_app_dir_configfile_from_the_workdir(tmp_path: Path) -> None:
    project = Project(name="p", path=str(tmp_path))
    (tmp_path / APP_CONFIGFILE).parent.mkdir(parents=True)
    (tmp_path / APP_CONFIGFILE).write_text(CONFIG_BODY)

    assert capture_config_snapshot(project, WORKFLOW, APP_CONFIGFILE, None) == (
        CONFIG_BODY
    )


@respx.mock
def test_capture_of_a_missing_app_dir_configfile_skips_the_fetch(
    tmp_path: Path,
) -> None:
    project = Project(name="p", path=str(tmp_path))
    route = respx.get(url__regex=r".*").mock(return_value=httpx.Response(200))

    assert capture_config_snapshot(project, WORKFLOW, APP_CONFIGFILE, None) is None
    assert not route.called


@respx.mock
def test_capture_refuses_an_app_dir_path_that_escapes_the_workdir(
    tmp_path: Path,
) -> None:
    workdir = tmp_path / "wd"
    workdir.mkdir()
    (tmp_path / "secret.yaml").write_text("x: 1\n")
    project = Project(name="p", path=str(workdir))
    route = respx.get(url__regex=r".*").mock(return_value=httpx.Response(200))

    escaping = ".pypsa-app/../../secret.yaml"
    assert capture_config_snapshot(project, WORKFLOW, escaping, None) is None
    assert not route.called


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


def test_triage_capture_refuses_a_run_store_token(tmp_path: Path) -> None:
    project = Project(name="p", path=str(tmp_path))
    token = ".pypsa-app/runs/job-1/store-token"
    (tmp_path / token).parent.mkdir(parents=True)
    (tmp_path / token).write_text("secret-bearer")

    assert capture_config_snapshot(project, WORKFLOW, token, None) is None


def test_a_non_utf8_study_config_snapshots_to_none(tmp_path: Path) -> None:
    project = Project(name="p", path=str(tmp_path))
    (tmp_path / APP_CONFIGFILE).parent.mkdir(parents=True)
    (tmp_path / APP_CONFIGFILE).write_bytes(b"a: 1  # \xe9\n")

    assert capture_config_snapshot(project, WORKFLOW, APP_CONFIGFILE, None) is None


@respx.mock
def test_a_non_utf8_workdir_config_records_no_remote_copy(tmp_path: Path) -> None:
    project = Project(name="p", path=str(tmp_path))
    (tmp_path / CONFIGFILE).parent.mkdir(parents=True)
    (tmp_path / CONFIGFILE).write_bytes(b"a: 1  # \xe9\n")
    respx.get(RAW_URL).mock(return_value=httpx.Response(200, text=CONFIG_BODY))

    # The local file is what runs, so a remote copy would misreport its config.
    assert capture_config_snapshot(project, WORKFLOW, CONFIGFILE, None) is None


@respx.mock
def test_an_unreadable_workdir_config_records_no_remote_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = Project(name="p", path=str(tmp_path))
    unreadable = tmp_path / CONFIGFILE
    unreadable.parent.mkdir(parents=True)
    unreadable.write_text("a: 1\n")
    respx.get(RAW_URL).mock(return_value=httpx.Response(200, text=CONFIG_BODY))

    # chmod(0) does not stop root, so the denied read is raised directly.
    read_text = Path.read_text

    def denied(self: Path, *args: object, **kwargs: object) -> str:
        if self.resolve() == unreadable.resolve():
            raise PermissionError(13, "Permission denied", str(self))
        return read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", denied)

    # Only a missing file falls back to the remote copy.
    assert capture_config_snapshot(project, WORKFLOW, CONFIGFILE, None) is None
