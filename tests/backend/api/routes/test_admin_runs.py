"""HTTP-seam tests for the admin run endpoints, listing everything and deleting past
project membership.

Runs are seeded terminal except in the active-run test, the one that reaches
``delete_run``'s settle-CANCELLED branch (covered in depth in test_runs_control.py).
"""

import logging
import uuid

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.admin import router as admin_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    ComputeBackendRow,
    LedgerEntry,
    LedgerKind,
    Meter,
    Project,
    ProjectRole,
    Run,
    RunStatus,
)
from pypsa_app.backend.services.access.audit import AUDIT_LOGGER
from tests.support.fakes.compute import FakeComputeBackend, install_fake_backend
from tests.support.statements import captured_statements
from tests.support.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    authenticate_as,
)


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((admin_router, "/admin"),)


def _add_hpc_backend(db: Session) -> ComputeBackendRow:
    b = ComputeBackendRow(
        name=f"hpc-{uuid.uuid4().hex[:6]}",
        type="slurm-ssh",
        is_active=True,
    )
    db.add(b)
    db.commit()
    return b


def add_run(
    db: Session,
    project: Project,
    status: RunStatus = RunStatus.COMPLETED,
    git_sha: str | None = None,
) -> Run:
    run = Run(
        id=uuid.uuid4(),
        backend_id=_add_hpc_backend(db).id,
        project_id=project.id,
        workflow="pypsa-eur",
        status=status,
        git_sha=git_sha,
    )
    db.add(run)
    db.commit()
    return run


# --- GET /admin/runs ---------------------------------------------------------


def test_admin_lists_everything_regardless_of_membership(
    app: FastAPI, db: Session
) -> None:
    add_run(db, add_project(db, add_user(db), name="private"))

    res = TestClient(app).get("/admin/runs")

    assert res.status_code == 200
    assert res.json()["meta"]["total"] == 1


def test_admin_list_sorts_by_cost(app: FastAPI, db: Session) -> None:
    project = add_project(db, add_user(db), name="private")
    spent = add_run(db, project)
    free = add_run(db, project)
    db.add(
        LedgerEntry(
            user_id=add_user(db).id,
            project_id=project.id,
            kind=LedgerKind.USAGE,
            meter=Meter.COMPUTE,
            amount=-500,
            quantity=1,
            source_kind="run",
            source_id=str(spent.id),
        )
    )
    db.commit()

    client = TestClient(app)

    def ids(direction: str) -> list[str]:
        res = client.get(f"/admin/runs?sort_by=cost&sort_dir={direction}")
        assert res.status_code == 200
        return [r["id"] for r in res.json()["data"]]

    assert ids("desc") == [str(spent.id), str(free.id)]
    assert ids("asc") == [str(free.id), str(spent.id)]


# --- refused and absent routes ---


def test_admin_run_routes_refuse_a_plain_user_and_an_unknown_run(
    app: FastAPI, db: Session
) -> None:
    run = add_run(db, add_project(db, add_user(db)))
    client = TestClient(app)

    def answers(rows: list[tuple[str, str, int, str]]) -> None:
        for method, path, status, fragment in rows:
            res = client.request(method, path.format(run=run.id, unknown=uuid.uuid4()))
            assert (res.status_code, fragment in res.text) == (status, True), (
                method,
                path,
            )

    answers(
        [
            ("DELETE", "/admin/runs/{unknown}", 404, "Run not found"),
            ("PATCH", "/admin/runs/{run}", 405, "Method Not Allowed"),
        ]
    )
    authenticate_as(app, add_user(db))
    answers(
        [
            ("GET", "/admin/runs", 403, "permission to perform"),
            ("DELETE", "/admin/runs/{run}", 403, "permission to perform"),
        ]
    )
    db.expire_all()
    assert db.get(Run, run.id) is not None


# --- DELETE /admin/runs/{id} -------------------------------------------------


def test_admin_delete_removes_the_row_even_when_delete_job_raises(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = add_project(db, add_user(db))
    run = add_run(db, project, git_sha="a" * 40)
    run_id = run.id

    fake = install_fake_backend(FakeComputeBackend())

    async def _boom(jid: str, workdir: str) -> None:
        msg = "backend unreachable"
        raise RuntimeError(msg)

    monkeypatch.setattr(fake, "delete", _boom)

    res = TestClient(app).delete(f"/admin/runs/{run_id}")

    assert res.status_code == 200
    with new_session() as fresh:
        assert fresh.get(Run, run_id) is None


def _overrides(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.message == "admin.override"]


def test_admin_delete_emits_the_audit_event(
    app: FastAPI, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    admin = admin_user(db)
    project = add_project(db, add_user(db))
    run = add_run(db, project, RunStatus.RUNNING)
    run_id = run.id
    fake = install_fake_backend(FakeComputeBackend())

    with caplog.at_level("INFO", logger=AUDIT_LOGGER):
        res = TestClient(app).delete(f"/admin/runs/{run_id}")

    assert res.status_code == 200
    assert res.json()["message"] == "Run removed"
    assert fake.deleted == [str(run_id)]
    with new_session() as fresh:
        assert fresh.get(Run, run_id) is None
    [record] = _overrides(caplog)
    assert record.actor_id == str(admin.id)
    assert record.project_id == str(project.id)
    assert record.action == f"DELETE /admin/runs/{run.id}"


@pytest.mark.parametrize(
    ("role", "audited"),
    [
        (ProjectRole.OWNER, 0),
        (ProjectRole.EDITOR, 1),
        (ProjectRole.VIEWER, 1),
    ],
    ids=["owner", "editor", "viewer"],
)
def test_admin_deleting_with_a_membership_row_is_audited_below_owner(
    app: FastAPI,
    db: Session,
    caplog: pytest.LogCaptureFixture,
    role: ProjectRole,
    audited: int,
) -> None:
    admin = admin_user(db)
    project = add_project(db, add_user(db))
    add_member(db, project, admin, role)
    run = add_run(db, project)
    run_id = run.id

    with caplog.at_level("INFO", logger=AUDIT_LOGGER):
        res = TestClient(app).delete(f"/admin/runs/{run_id}")

    assert res.status_code == 200
    assert len(_overrides(caplog)) == audited
    with new_session() as fresh:
        assert fresh.get(Run, run_id) is None


def test_admin_list_leaves_the_run_arguments_unread(app: FastAPI, db: Session) -> None:
    run = add_run(db, add_project(db, add_user(db), name="private"))

    with captured_statements() as statements:
        res = TestClient(app).get("/admin/runs")

    assert res.status_code == 200
    assert [r["id"] for r in res.json()["data"]] == [str(run.id)]
    # The total's COUNT names every column in its subquery but reads none.
    assert [
        sql
        for sql, _ in statements.touching("snakemake_args")
        if not sql.startswith("SELECT count(*)")
    ] == []
