"""Run routes: creation, backend allowlist, layout and snakemake args."""

import shutil
import uuid
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.auth import router as auth_router
from pypsa_app.backend.bucket.client import BucketUnavailableError
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import (
    ComputeBackendRow,
    Job,
    LedgerEntry,
    LedgerKind,
    Project,
    ProjectRole,
    Run,
    RunDelivery,
    RunStatus,
    User,
)
from pypsa_app.backend.services.accounts import users as users_service
from pypsa_app.backend.services.metering.wallets import update_wallet
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.paths import project_dir
from runner._models import JobStatusResponse
from tests.backend.api.routes.runs.helpers import (
    _add_hpc_backend,
    add_local_backend,
    add_pinned_project,
    add_run,
)
from tests.support.fakes.compute import FakeComputeBackend, install_fake_backend
from tests.support.git import mark_checkout
from tests.support.jobs import drain_jobs
from tests.support.settings import (
    EXEC_HOST_SETTINGS,
    override_sign_up,
    settings_override,
)
from tests.support.users import (
    GOOD_PASSWORD,
    add_member,
    add_project,
    add_user,
    admin_user,
    authenticate_as,
)

JSON = {"Accept": "application/json"}


def restrict(db: Session, backend: ComputeBackendRow, *users: User) -> None:
    """Close ``backend`` to everyone but ``users`` and the admins."""
    backend.restricted = True
    backend.allowlist_users = list(users)
    db.commit()


# --- backend access: the row's flag plus the listed users -----------------


def test_member_sees_and_uses_an_unrestricted_backend(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    backend = add_local_backend(app, db)
    owner = add_user(db)
    project = add_pinned_project(db, owner, str(tmp_path / "no-such-origin"))
    member = add_user(db)
    add_member(db, project, member, ProjectRole.EDITOR)
    authenticate_as(app, member)
    client = TestClient(app)

    listing = client.get("/runs/backends")
    assert listing.status_code == 200
    assert [b["id"] for b in listing.json()] == [str(backend.id)]

    res = client.post("/runs/", headers=JSON, json={"project_id": str(project.id)})
    assert res.status_code == 201, res.text
    assert res.json()["effective_role"] == "editor"
    # Its workflow has no layout file.
    assert res.json()["keep"] == []


def test_a_restricted_backend_is_closed_to_an_unlisted_member(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """A second, unrestricted backend keeps ``available`` non-empty, so the
    request lands on the specific-backend 403 branch rather than the
    no-backends-at-all 503."""
    backend = add_local_backend(app, db)
    _add_hpc_backend(db)
    owner = add_user(db)
    project = add_pinned_project(db, owner, str(tmp_path / "no-such-origin"))
    member = add_user(db)
    other = add_user(db)
    add_member(db, project, member, ProjectRole.EDITOR)
    restrict(db, backend, other)
    authenticate_as(app, member)
    client = TestClient(app)

    listing = client.get("/runs/backends")
    assert listing.status_code == 200
    assert backend.id not in {uuid.UUID(b["id"]) for b in listing.json()}

    res = client.post(
        "/runs/",
        headers=JSON,
        json={"project_id": str(project.id), "backend_id": str(backend.id)},
    )
    assert res.status_code == 403
    assert res.json()["detail"] == "You don't have access to the requested backend"


def test_member_on_the_allowlist_sees_and_uses_the_backend(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    backend = add_local_backend(app, db)
    owner = add_user(db)
    project = add_pinned_project(db, owner, str(tmp_path / "no-such-origin"))
    member = add_user(db)
    add_member(db, project, member, ProjectRole.EDITOR)
    restrict(db, backend, member)
    authenticate_as(app, member)
    client = TestClient(app)

    listing = client.get("/runs/backends")
    assert [b["id"] for b in listing.json()] == [str(backend.id)]

    res = client.post(
        "/runs/",
        headers=JSON,
        json={"project_id": str(project.id), "backend_id": str(backend.id)},
    )
    assert res.status_code == 201, res.text


def test_admin_uses_a_restricted_backend_without_being_allowlisted(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    backend = add_local_backend(app, db)
    other = add_user(db)
    restrict(db, backend, other)
    admin = admin_user(db)
    project = add_pinned_project(db, admin, str(tmp_path / "no-such-origin"))
    authenticate_as(app, admin)
    client = TestClient(app)

    listing = client.get("/runs/backends")
    assert [b["id"] for b in listing.json()] == [str(backend.id)]

    res = client.post(
        "/runs/",
        headers=JSON,
        json={"project_id": str(project.id), "backend_id": str(backend.id)},
    )
    assert res.status_code == 201, res.text


def test_deleting_the_last_listed_user_keeps_the_backend_closed(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    local = add_local_backend(app, db)
    slurm = _add_hpc_backend(db)
    listed = add_user(db)
    restrict(db, slurm, listed)
    member = add_user(db)
    project = add_pinned_project(db, member, str(tmp_path / "no-such-origin"))
    add_member(db, project, member, ProjectRole.EDITOR)
    users_service.delete_user(db, listed, actor=admin_user(db))
    authenticate_as(app, member)
    client = TestClient(app)

    listing = client.get("/runs/backends")
    assert [b["id"] for b in listing.json()] == [str(local.id)]

    res = client.post(
        "/runs/",
        headers=JSON,
        json={"project_id": str(project.id), "backend_id": str(slurm.id)},
    )
    assert res.status_code == 403
    assert res.json()["detail"] == "You don't have access to the requested backend"


def test_a_restricted_backend_with_an_empty_list_is_for_admins(
    app: FastAPI, db: Session
) -> None:
    backend = add_local_backend(app, db)
    restrict(db, backend)
    client = TestClient(app)

    authenticate_as(app, add_user(db))
    assert client.get("/runs/backends").json() == []

    authenticate_as(app, admin_user(db))
    listing = client.get("/runs/backends")
    assert [b["id"] for b in listing.json()] == [str(backend.id)]


def test_an_unrestricted_backend_stays_open_beside_its_list(
    app: FastAPI, db: Session
) -> None:
    backend = add_local_backend(app, db)
    backend.allowlist_users.append(add_user(db))
    db.commit()
    authenticate_as(app, add_user(db))

    listing = TestClient(app).get("/runs/backends")

    assert [b["id"] for b in listing.json()] == [str(backend.id)]


@pytest.mark.parametrize("open_signup", [True, False])
@pytest.mark.parametrize(
    ("who", "has_list"),
    [
        ("member", False),
        ("member", True),
        ("listed", True),
        ("admin", False),
        ("admin", True),
    ],
)
def test_open_signup_closes_a_slurm_backend_without_a_user_list(
    app: FastAPI, db: Session, *, open_signup: bool, who: str, has_list: bool
) -> None:
    override_sign_up(open_signup=open_signup)
    local = add_local_backend(app, db)
    slurm = _add_hpc_backend(db)
    user = admin_user(db) if who == "admin" else add_user(db)
    if has_list:
        restrict(db, slurm, user if who == "listed" else add_user(db))
    authenticate_as(app, user)

    listing = TestClient(app).get("/runs/backends")

    sees_slurm = who in ("admin", "listed") or (not has_list and not open_signup)
    expected = {str(local.id)} | ({str(slurm.id)} if sees_slurm else set())
    assert {b["id"] for b in listing.json()} == expected


def test_open_signup_refuses_a_launch_on_the_closed_backend(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    add_local_backend(app, db)
    slurm = _add_hpc_backend(db)
    owner = add_user(db)
    project = add_pinned_project(db, owner, str(tmp_path / "no-such-origin"))
    member = add_user(db)
    add_member(db, project, member, ProjectRole.EDITOR)
    authenticate_as(app, member)
    # Turned on after the app was built, as a live change would be.
    override_sign_up(open_signup=True)

    res = TestClient(app).post(
        "/runs/",
        headers=JSON,
        json={"project_id": str(project.id), "backend_id": str(slurm.id)},
    )

    assert res.status_code == 403
    assert res.json()["detail"] == "You don't have access to the requested backend"


def test_create_with_two_non_local_backends_and_no_pick_is_422(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _add_hpc_backend(db)
    _add_hpc_backend(db)
    admin = admin_user(db)
    project = add_pinned_project(db, admin, str(tmp_path / "no-such-origin"))
    authenticate_as(app, admin)

    res = TestClient(app).post(
        "/runs/", headers=JSON, json={"project_id": str(project.id)}
    )

    assert res.status_code == 422
    assert (
        res.json()["detail"]
        == "A backend is required when multiple backends are available"
    )


def test_inactive_backend_stays_hidden_regardless_of_allowlist(
    app: FastAPI, db: Session
) -> None:
    backend = ComputeBackendRow(name="off", type="slurm-ssh", is_active=False)
    db.add(backend)
    db.commit()
    member = add_user(db)
    restrict(db, backend, member)

    authenticate_as(app, member)
    member_listing = TestClient(app).get("/runs/backends")
    assert member_listing.json() == []

    authenticate_as(app, admin_user(db))
    admin_listing = TestClient(app).get("/runs/backends")
    assert admin_listing.json() == []


def test_create_without_any_backend_is_503(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))

    res = TestClient(app).post(
        "/runs/", headers=JSON, json={"project_id": str(project.id)}
    )

    assert res.status_code == 503


def test_create_with_an_unknown_backend_id_is_403(app: FastAPI, db: Session) -> None:
    _add_hpc_backend(db)
    project = add_project(db, admin_user(db))

    res = TestClient(app).post(
        "/runs/",
        headers=JSON,
        json={"project_id": str(project.id), "backend_id": str(uuid.uuid4())},
    )

    assert res.status_code == 403
    assert res.json()["detail"] == "You don't have access to the requested backend"


def test_create_submits_through_the_mocked_client(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """The route only queues the run, the backend is reached when a worker runs it."""
    backend = add_local_backend(app, db)
    project = add_pinned_project(db, admin_user(db), str(tmp_path / "no-such-origin"))
    client = FakeComputeBackend(
        [JobStatusResponse(job_id="ignored", state="exited", exit_code=0)]
    )
    install_fake_backend(client)

    res = TestClient(app).post(
        "/runs/",
        headers=JSON,
        json={"project_id": str(project.id), "backend_id": str(backend.id)},
    )

    assert res.status_code == 201
    body = res.json()
    assert body["status"] == "QUEUED"
    run_id = uuid.UUID(body["id"])
    assert client.created == []
    with new_session() as fresh:
        job = queue.open_job(fresh, "run", run_id)
        assert job is not None
        assert job.group_key == f"project:{project.id}"
        assert job.claimed_by is None

    assert drain_jobs(kinds=("run",)) == 1

    with new_session() as fresh:
        row = fresh.get(Run, run_id)
        assert row is not None
        assert row.status is RunStatus.COMPLETED
    # The backend is keyed by the caller-picked job id, so submit under the run id.
    assert [job_id for job_id, _spec in client.created] == [str(run_id)]


def test_create_by_viewer_is_403(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    add_local_backend(app, db)
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)

    res = TestClient(app).post(
        "/runs/", headers=JSON, json={"project_id": str(project.id)}
    )

    assert res.status_code == 403


def _cold_editor_post(
    app: FastAPI, db: Session, tmp_path: Path
) -> tuple[Project, TestClient]:
    owner = add_user(db)
    project = add_pinned_project(db, owner, str(tmp_path / "no-such-origin"))
    project.snapshot_version = 3
    db.commit()
    shutil.rmtree(project_dir(project))
    add_local_backend(app, db)
    editor = add_user(db)
    add_member(db, project, editor, ProjectRole.EDITOR)
    authenticate_as(app, editor)
    return project, TestClient(app)


def test_create_accepts_a_cold_workdir_that_has_a_snapshot(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The api rebuilds a cold workdir before it reads the layout and config."""
    ensured: list[uuid.UUID] = []
    holder: list[Project] = []

    def restore(project_id: uuid.UUID, **_kw: object) -> None:
        ensured.append(project_id)
        mark_checkout(project_dir(holder[0]))

    monkeypatch.setattr(
        "pypsa_app.backend.services.runs.dispatch.ensure_current", restore
    )
    project, client = _cold_editor_post(app, db, tmp_path)
    holder.append(project)

    res = client.post("/runs/", headers=JSON, json={"project_id": str(project.id)})

    assert res.status_code == 201, res.text
    assert ensured == [project.id]


def test_create_refuses_when_ensure_current_leaves_the_workdir_cold(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ensure_current may return without restoring, e.g. while another run is live."""
    monkeypatch.setattr(
        "pypsa_app.backend.services.runs.dispatch.ensure_current",
        lambda _id, **_kw: None,
    )
    project, client = _cold_editor_post(app, db, tmp_path)

    res = client.post("/runs/", headers=JSON, json={"project_id": str(project.id)})

    assert res.status_code == 409, res.text
    assert res.json()["code"] == "workflow_not_ready"


@pytest.mark.parametrize(
    ("error", "shown"),
    [
        pytest.param(
            BucketUnavailableError("bucket down"),
            "The project's workdir could not be restored, try again shortly.",
            id="bucket-down",
        ),
        pytest.param(
            UnavailableError("the files are being published"),
            "the files are being published",
            id="lock-held",
        ),
    ],
)
def test_create_answers_503_when_the_workdir_cannot_be_restored(
    app: FastAPI,
    db: Session,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    shown: str,
) -> None:
    def fail(_id: uuid.UUID, **_kw: object) -> None:
        raise error

    monkeypatch.setattr("pypsa_app.backend.services.runs.dispatch.ensure_current", fail)
    project, client = _cold_editor_post(app, db, tmp_path)

    res = client.post("/runs/", headers=JSON, json={"project_id": str(project.id)})

    assert res.status_code == 503, res.text
    assert res.json()["detail"] == shown


def test_create_refuses_a_cold_workdir_without_a_snapshot(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    owner = add_user(db)
    project = add_pinned_project(db, owner, str(tmp_path / "no-such-origin"))
    shutil.rmtree(project_dir(project))
    add_local_backend(app, db)
    editor = add_user(db)
    add_member(db, project, editor, ProjectRole.EDITOR)
    authenticate_as(app, editor)

    res = TestClient(app).post(
        "/runs/", headers=JSON, json={"project_id": str(project.id)}
    )

    assert res.status_code == 409, res.text
    assert res.json()["code"] == "workflow_not_ready"


def test_create_is_refused_while_an_earlier_run_is_unpublished(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    owner = add_user(db)
    project = add_pinned_project(db, owner, str(tmp_path / "no-such-origin"))
    add_local_backend(app, db)
    pending = add_run(db, project)
    pending.delivery = RunDelivery.PENDING
    editor = add_user(db)
    add_member(db, project, editor, ProjectRole.EDITOR)
    authenticate_as(app, editor)

    res = TestClient(app).post(
        "/runs/", headers=JSON, json={"project_id": str(project.id)}
    )

    assert res.status_code == 409
    assert res.json()["code"] == "delivery_pending"
    assert res.json()["run_id"] == str(pending.id)
    assert db.scalar(select(Run).where(Run.id != pending.id)) is None


def _layout_project(
    app: FastAPI, db: Session, tmp_path: Path, layout: str | None
) -> tuple[Project, TestClient]:
    owner = add_user(db)
    project = add_pinned_project(db, owner, str(tmp_path / "no-such-origin"))
    if layout is not None:
        (project_dir(project) / "workdir-layout.yaml").write_text(layout)
    add_local_backend(app, db)
    editor = add_user(db)
    add_member(db, project, editor, ProjectRole.EDITOR)
    authenticate_as(app, editor)
    return project, TestClient(app)


def _stored_run(run_id: str) -> Run:
    with new_session() as session:
        row = session.get(Run, uuid.UUID(run_id))
        assert row is not None
        session.expunge(row)
        return row


def test_create_stores_the_workflows_declared_layout(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    project, client = _layout_project(app, db, tmp_path, "keep: [/resources/]\n")

    res = client.post("/runs/", headers=JSON, json={"project_id": str(project.id)})

    assert res.status_code == 201, res.text
    body = res.json()
    assert body["keep"] == ["/resources/"]
    row = _stored_run(body["id"])
    assert row.keep == ["/resources/"]


def test_a_malformed_layout_is_422_and_leaves_no_run_behind(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    project, client = _layout_project(app, db, tmp_path, None)
    layout_file = project_dir(project) / "workdir-layout.yaml"
    for layout, fragment in [
        ("pul: [a]\n", "unknown key 'pul'"),
        ("keep: results\n", "'keep' must be a list of strings"),
    ]:
        layout_file.write_text(layout)
        res = client.post("/runs/", headers=JSON, json={"project_id": str(project.id)})

        assert res.status_code == 422, res.text
        assert res.json()["detail"].startswith("workdir-layout.yaml")
        assert fragment in res.json()["detail"]
        assert str(tmp_path) not in res.json()["detail"]
    db.expire_all()
    assert db.scalars(select(Run).where(Run.project_id == project.id)).all() == []


def test_a_refused_snakemake_arg_is_422_and_leaves_no_run_behind(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    project, client = _layout_project(app, db, tmp_path, None)
    for args, named in [
        (["--unlock"], ["--unlock"]),
        (["-n"], ["--dry-run"]),
        (["--profile", "x"], ["--profile", "compute backend"]),
        (["--configfile", "x.yaml"], ["--configfile", "set by the run request"]),
    ]:
        res = client.post(
            "/runs/",
            headers=JSON,
            json={"project_id": str(project.id), "snakemake_args": args},
        )
        assert res.status_code == 422, res.text
        assert all(fragment in res.json()["detail"] for fragment in named), args
    db.expire_all()
    assert db.scalars(select(Run).where(Run.project_id == project.id)).all() == []
    assert db.scalars(select(Job)).all() == []


def test_allowed_snakemake_args_are_stored_raw(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    project, client = _layout_project(app, db, tmp_path, None)
    args = ["--set-resources", "a:mem=1", "--set-resources", "b:mem=2"]
    args += ["--config", "a=1", "--cores", "4"]

    res = client.post(
        "/runs/",
        headers=JSON,
        json={"project_id": str(project.id), "snakemake_args": args},
    )

    assert res.status_code == 201, res.text
    assert _stored_run(res.json()["id"]).snakemake_args == args


def test_snakemake_args_at_the_limits_are_stored(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    project, client = _layout_project(app, db, tmp_path, None)
    args = ["a" * 1000] * 100

    res = client.post(
        "/runs/",
        headers=JSON,
        json={"project_id": str(project.id), "snakemake_args": args},
    )

    assert res.status_code == 201, res.text
    assert _stored_run(res.json()["id"]).snakemake_args == args


@pytest.mark.parametrize(
    "extra",
    [
        {"snakemake_args": ["a"] * 101},
        {"snakemake_args": ["a" * 1001]},
        {"configfile": "c" * 513},
    ],
    ids=["101 args", "arg of 1001", "configfile of 513"],
)
def test_a_run_body_over_a_limit_is_refused(
    app: FastAPI, db: Session, tmp_path: Path, extra: dict
) -> None:
    project, client = _layout_project(app, db, tmp_path, None)

    res = client.post(
        "/runs/", headers=JSON, json={"project_id": str(project.id), **extra}
    )

    assert res.status_code == 422, res.text
    assert res.json()["detail"][0]["type"] in {"too_long", "string_too_long"}
    assert db.scalars(select(Run).where(Run.project_id == project.id)).all() == []


def test_create_in_unknown_project_is_404(app: FastAPI, db: Session) -> None:
    authenticate_as(app, add_user(db))

    res = TestClient(app).post(
        "/runs/", headers=JSON, json={"project_id": str(uuid.uuid4())}
    )

    assert res.status_code == 404


# --- a backend that cannot be built refuses at request time --------


def add_slurm_ssh_backend(db: Session) -> ComputeBackendRow:
    """An active row added straight to the DB, bypassing ``sync_backends``: no
    backends file declares it, so ``compute_backend_for`` cannot build it.
    """
    b = ComputeBackendRow(name="cluster", type="slurm-ssh", is_active=True)
    db.add(b)
    db.commit()
    return b


def test_create_on_a_backend_it_cannot_build_is_503(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    owner = admin_user(db)
    project = add_pinned_project(db, owner, str(tmp_path / "no-such-origin"))
    backend = add_slurm_ssh_backend(db)

    res = TestClient(app).post(
        "/runs/",
        headers=JSON,
        json={"project_id": str(project.id), "backend_id": str(backend.id)},
    )

    assert res.status_code == 503
    assert (
        res.json()["detail"] == "backend 'cluster' is not declared in the backends file"
    )
    with new_session() as session:
        row = session.scalar(select(Run).where(Run.backend_id == backend.id))
        assert row is None


# --- no backend to run on ---------------------------------------------------


def _launch(app: FastAPI, db: Session, tmp_path: Path, user: User):
    project = add_pinned_project(db, user, str(tmp_path / "no-such-origin"))
    add_member(db, project, user, ProjectRole.EDITOR)
    authenticate_as(app, user)
    client = TestClient(app)
    res = client.post("/runs/", headers=JSON, json={"project_id": str(project.id)})
    return client, res


def test_a_launch_with_execution_off_says_how_to_turn_it_on(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    backends = tmp_path / "backends.yaml"
    backends.write_text("backends: []\n")
    settings_override(
        mode="server",
        runs={"exec_runtime": "disabled", "backends_file": str(backends)},
    )
    assert settings.runs_enabled is False

    client, res = _launch(app, db, tmp_path, admin_user(db))

    assert res.status_code == 503, res.text
    assert res.json()["detail"] == (
        "Code execution is off on this server. An operator turns it on by choosing "
        "a runtime with EXEC_RUNTIME in the compose environment "
        "(PYPSA_APP_RUNS_EXEC_RUNTIME), see docs/runs.md"
    )
    assert client.get("/runs/", headers=JSON).status_code == 200


def test_a_launch_with_execution_on_but_no_backend_says_how_to_add_one(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    backends = tmp_path / "backends.yaml"
    backends.write_text("backends: []\n")
    settings_override(
        mode="server",
        runs={
            **EXEC_HOST_SETTINGS["runs"],
            "exec_runtime": "microvm",
            "local_enabled": False,
            "backends_file": str(backends),
        },
    )
    assert settings.exec_active is True
    assert settings.runs_enabled is False

    _, res = _launch(app, db, tmp_path, admin_user(db))

    assert res.status_code == 503, res.text
    assert res.json()["detail"] == (
        "No run backend is configured on this server. An operator turns on "
        "PYPSA_APP_RUNS_LOCAL_ENABLED or declares one in the backends file, "
        "see docs/backends.md"
    )


def test_a_launch_by_a_member_without_a_backend_says_to_ask_an_admin(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    settings_override(
        mode="server",
        runs={**EXEC_HOST_SETTINGS["runs"], "exec_runtime": "microvm"},
    )
    assert settings.runs_enabled is True
    restrict(db, _add_hpc_backend(db), add_user(db))

    _, res = _launch(app, db, tmp_path, add_user(db))

    assert res.status_code == 503, res.text
    assert res.json()["detail"] == (
        "No execution backend is available to you. Ask an admin for access"
    )


# --- the budget gate -------------------------------------------------------


def _gated_run(app: FastAPI, db: Session, tmp_path: Path, **settings: object):
    settings_override(mode="server", **EXEC_HOST_SETTINGS, **settings)
    add_local_backend(app, db)
    user = add_user(db)
    project = add_pinned_project(db, user, str(tmp_path / "no-such-origin"))
    add_member(db, project, user, ProjectRole.EDITOR)
    authenticate_as(app, user)
    res = TestClient(app).post(
        "/runs/", headers=JSON, json={"project_id": str(project.id)}
    )
    return user, res


def test_a_wallet_at_zero_is_refused_with_402(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _, res = _gated_run(app, db, tmp_path, billing={"enabled": True})
    assert res.status_code == 402, res.text
    assert res.json()["code"] == "budget_exhausted"
    assert "0" in res.json()["detail"]
    assert "balance" in res.json()["detail"]
    assert db.scalar(select(Run.id)) is None


def test_a_no_limit_wallet_far_below_zero_dispatches(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    settings_override(mode="server", **EXEC_HOST_SETTINGS, billing={"enabled": True})
    add_local_backend(app, db)
    user = add_user(db)
    update_wallet(db, user.id, {"no_limit": True})
    db.add(LedgerEntry(user_id=user.id, kind=LedgerKind.USAGE, amount=-(10**12)))
    db.commit()
    project = add_pinned_project(db, user, str(tmp_path / "no-such-origin"))
    add_member(db, project, user, ProjectRole.EDITOR)
    authenticate_as(app, user)
    res = TestClient(app).post(
        "/runs/", headers=JSON, json={"project_id": str(project.id)}
    )
    assert res.status_code == 201, res.text


def _first_run_after_sign_up(
    app: FastAPI, db: Session, tmp_path: Path, default_credit: int | None
):
    """Register through the open sign-up, then start the new account's first run."""
    override_sign_up(open_signup=True)
    settings_override(
        auth={"registration_verify_email": False},
        billing={"enabled": True, "default_monthly_credit": default_credit},
    )
    add_local_backend(app, db)
    app.include_router(auth_router, prefix="/auth")
    client = TestClient(app)
    registered = client.post(
        "/auth/register",
        json={
            "username": "newcomer",
            "email": "newcomer@example.com",
            "password": GOOD_PASSWORD,
        },
    )
    assert registered.status_code == 201, registered.text
    user = db.scalars(select(User).where(User.username == "newcomer")).one()
    project = add_pinned_project(db, user, str(tmp_path / "no-such-origin"))
    add_member(db, project, user, ProjectRole.EDITOR)
    authenticate_as(app, user)
    return client.post("/runs/", headers=JSON, json={"project_id": str(project.id)})


def test_a_new_account_without_a_default_credit_is_refused_its_first_run(
    app: FastAPI, db: Session, tmp_path: Path, fake_session_store
) -> None:
    res = _first_run_after_sign_up(app, db, tmp_path, default_credit=None)

    assert res.status_code == 402, res.text
    assert db.scalar(select(Run.id)) is None


def test_a_new_account_runs_on_the_default_credit_granted_once(
    app: FastAPI, db: Session, tmp_path: Path, fake_session_store
) -> None:
    res = _first_run_after_sign_up(app, db, tmp_path, default_credit=5)

    assert res.status_code == 201, res.text
    topups = select(LedgerEntry.amount).where(LedgerEntry.kind == LedgerKind.TOPUP)
    assert list(db.scalars(topups)) == [5_000_000]
