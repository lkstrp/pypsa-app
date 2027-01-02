"""Project-required run creation and keyed dispatch, end to end.

The pinning and payload rules run against a fake compute backend. The full
lifecycle runs the real run body against a throwaway local git remote, with
only pixi faked (a trivial always-succeeds shim on PATH) so no real snakemake
executes.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import uuid
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.projects import router as projects_router
from pypsa_app.backend.api.routes.runs import router as runs_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import ErrorCode
from pypsa_app.backend.main import create_app
from pypsa_app.backend.models import (
    ComputeBackendRow,
    MessageStatus,
    Project,
    Run,
    RunStatus,
    User,
)
from pypsa_app.backend.services.assistant.turn_changes import TurnChanges, save_record
from pypsa_app.backend.services.assistant.turn_sink import ChangesRecorded, TurnSink
from pypsa_app.backend.services.assistant.turn_undo import undo_turn
from pypsa_app.backend.services.projects.history import commit_pending
from pypsa_app.backend.services.projects.workdir import (
    read_workdir_file,
    upload_workdir_file,
    write_workdir_file,
)
from pypsa_app.backend.services.runs import control
from pypsa_app.backend.services.runs.dispatch import RunCreateParams, dispatch_run
from pypsa_app.backend.services.runs.live import RunInProgressError
from pypsa_app.backend.workdir import history
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.worker.jobs.run import _transfers
from runner._models import JobStatusResponse
from tests.support.agent_monitors import add_session
from tests.support.app import LOCAL_BASE_URL
from tests.support.fakes.compute import (
    FakeComputeBackend,
    install_fake_backend,
)
from tests.support.flows import create_project, create_project_full, local_git_origin
from tests.support.git import (
    checkout_state,
    clone_seeded,
    git,
    mark_checkout,
    seed_workflow,
)
from tests.support.jobs import drain_jobs
from tests.support.networks import check_by_study
from tests.support.settings import settings_override
from tests.support.template import downloads_fail, source_state
from tests.support.turns import add_prompt, add_reply, own_paths
from tests.support.users import add_project, admin_user, editor_access
from tests.support.workdir import add_live_run, poll_run_status
from tests.support.worker import IdleWorker

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import APIRouter, FastAPI
    from sqlalchemy.orm import Session


def provisioned_dir(project_id) -> Path:
    """The workdir of a provisioned project, for a test holding only its id."""
    return project_dir(Project(id=uuid.UUID(str(project_id)), name="p"))


API = "/api/v1"
JSON = {"Accept": "application/json"}
WORKFLOW = "https://github.com/PyPSA/pypsa-eur"
OTHER_WORKFLOW = "https://github.com/PyPSA/pypsa-earth"


# --- pinning and payload, against a fake compute backend -----------------


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return (
        (runs_router, "/runs"),
        (projects_router, "/projects"),
    )


def add_backend(app: FastAPI, db: Session) -> ComputeBackendRow:
    b = ComputeBackendRow(name="local", type="local")
    db.add(b)
    db.commit()
    return b


def _terminal_backend(monkeypatch: pytest.MonkeyPatch) -> FakeComputeBackend:
    """A fake compute backend for the run job to submit through.

    A terminal status lets each submission return without entering the monitor loop.
    """
    return install_fake_backend(
        FakeComputeBackend(
            [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
        ),
    )


def _pin_and_mark_checkout(project_id: str, workflow_url: str) -> None:
    """Pin the project directly and drop a marker checkout on disk.

    Only ``has_workflow``'s presence check needs satisfying here: these
    tests dispatch through a fake compute backend, which never touches
    the local tree.
    """
    with new_session() as session:
        project = session.get(Project, uuid.UUID(project_id))
        project.workflow_url = workflow_url
        project.workflow_sha = "a" * 40
        session.commit()
    mark_checkout(provisioned_dir(project_id))


def test_missing_project_id_is_422(app: FastAPI, db: Session) -> None:
    add_backend(app, db)
    res = TestClient(app).post("/runs/", json={})

    assert res.status_code == 422


def test_a_run_needs_the_checkout_not_only_its_pin(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Refused with no pin, a url alone and a sha alone."""
    add_backend(app, db)
    _terminal_backend(monkeypatch)
    client = TestClient(app)
    project_id = create_project(client)

    for pin in ({}, {"workflow_url": WORKFLOW}, {"workflow_sha": "abc123"}):
        with new_session() as session:
            project = session.get(Project, uuid.UUID(project_id))
            project.workflow_url = pin.get("workflow_url")
            project.workflow_sha = pin.get("workflow_sha")
            session.commit()

        res = client.post("/runs/", json={"project_id": project_id})

        assert res.status_code == 409, pin
        assert res.json()["code"] == ErrorCode.WORKFLOW_NOT_READY


@pytest.mark.parametrize(
    "extra",
    [{}, {"workflow": OTHER_WORKFLOW, "git_ref": "some-branch"}],
    ids=["plain", "legacy-workflow-and-git-ref"],
)
def test_pinned_project_with_a_checkout_dispatches_the_pinned_workflow(
    app: FastAPI,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    extra: dict[str, str],
) -> None:
    """Stale `workflow` and `git_ref` in the body are ignored, the pin runs."""
    add_backend(app, db)
    fake = _terminal_backend(monkeypatch)
    client = TestClient(app)
    project_id = create_project(client)
    _pin_and_mark_checkout(project_id, WORKFLOW)

    res = client.post("/runs/", json={"project_id": project_id, **extra})

    assert res.status_code == 201, res.text
    # Submission happens when a worker executes the run job.
    assert drain_jobs(kinds=("run",)) == 1
    assert len(fake.created) == 1
    spec = fake.created[0][1]
    assert spec.workdir_path == str(provisioned_dir(project_id))
    # JobCreate has no cache/import fields for them to leak onto.
    for gone in ("cache", "cache_key", "cache_dirs", "import_networks", "local_path"):
        assert not hasattr(spec, gone)


# --- full lifecycle, against the real run body ---------------------------


@pytest.fixture
def local_app(tmp_path, nc_file, monkeypatch: pytest.MonkeyPatch):
    """A local-mode app whose runs execute the real run body.

    A trivial always-succeeds pixi shim goes on PATH and leaves a network file behind in
    the workdir, like a workflow.
    """
    bindir = tmp_path / "bin"
    bindir.mkdir()
    shim = bindir / "pixi"
    shim.write_text(
        # The pause keeps the file's mtime after the run's `started_at`, which
        # is stamped once `create` returns, so the record credits the run.
        '#!/bin/bash\n[ "$1" = "install" ] && exit 0\n'
        "sleep 0.5\nmkdir -p results/networks\n"
        f"cp '{nc_file}' results/networks/solved.nc\n"
    )
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")

    settings_override(mode="local", app={"data_dir": str(tmp_path)})
    with TestClient(
        create_app(worker_factory=IdleWorker, require_local_token=False),
        base_url=LOCAL_BASE_URL,
    ) as client:
        yield client


def _submit(client: TestClient, project_id: str) -> str:
    """Seed the project's workdir from a fresh local git repository, standing in
    for the workspace endpoint these tests don't exercise, then submit."""
    with new_session() as db:
        project = db.get(Project, uuid.UUID(project_id))
        unseeded = project.workflow_url is None
    if unseeded:
        seed_workflow(uuid.UUID(project_id), local_git_origin())
    res = client.post(f"{API}/runs/", headers=JSON, json={"project_id": project_id})
    assert res.status_code == 201, res.text
    return res.json()["id"]


def test_run_completes_records_git_state_and_holds_its_networks(
    local_app: TestClient,
) -> None:
    project_id = create_project_full(local_app)
    # The workflow has no result pattern, so its output would only be listed.
    with new_session() as db:
        project = db.get(Project, uuid.UUID(project_id))
        check_by_study(db, project, "results/networks/solved.nc")
    run_id = _submit(local_app, project_id)

    assert poll_run_status(local_app, run_id, "COMPLETED") == "COMPLETED"
    detail = local_app.get(f"{API}/runs/{run_id}", headers=JSON).json()
    checkout = provisioned_dir(project_id)
    head_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=checkout,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert detail["git_sha"] == head_sha
    assert detail["project_id"] == project_id

    record = checkout / "results" / "networks" / "solved.record"
    assert record.is_dir()
    listing = local_app.get(f"{API}/projects/{project_id}/networks", headers=JSON)
    entry = {e["path"]: e for e in listing.json()["data"]}[
        "results/networks/solved.record"
    ]
    assert entry["state"] == "ready"
    assert entry["run_id"] == run_id


def test_a_failing_conversion_never_fails_the_run(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_args: object, **_kwargs: object) -> None:
        msg = "conversion exploded"
        raise RuntimeError(msg)

    monkeypatch.setattr(_transfers, "reconcile", boom)
    project_id = create_project_full(local_app)
    run_id = _submit(local_app, project_id)

    assert poll_run_status(local_app, run_id, "COMPLETED") == "COMPLETED"


def test_second_run_on_the_same_project_completes_after_the_first(
    local_app: TestClient,
) -> None:
    project_id = create_project_full(local_app)
    first = _submit(local_app, project_id)
    second = _submit(local_app, project_id)

    assert poll_run_status(local_app, first, "COMPLETED") == "COMPLETED"
    assert poll_run_status(local_app, second, "COMPLETED") == "COMPLETED"


def test_run_deletion_leaves_workdir_files_on_disk(local_app: TestClient) -> None:
    project_id = create_project_full(local_app)
    run_id = _submit(local_app, project_id)
    poll_run_status(local_app, run_id, "COMPLETED")

    # A file the run would have produced in the shared workdir.
    sentinel = provisioned_dir(project_id) / "results" / "out.csv"
    sentinel.parent.mkdir(parents=True, exist_ok=True)
    sentinel.write_text("kept")

    res = local_app.delete(f"{API}/runs/{run_id}", headers=JSON)
    assert res.status_code == 200

    assert sentinel.read_text() == "kept"


# --- browse, download, upload over HTTP --------------------------


def _materialize_workspace(project_id: str) -> None:
    """Stand in for a fill: turn the project dir into a git checkout."""
    root = provisioned_dir(project_id)
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True, capture_output=True)
    with new_session() as db:
        db.get(Project, uuid.UUID(project_id)).workflow_sha = "a" * 40
        db.commit()


@pytest.mark.parametrize(
    ("path", "name", "payload"),
    [
        ("inputs/data.txt", "data.txt", b"payload"),
        ("networks/x.nc", "x.nc", b"data"),
    ],
    ids=["relative-path", "networks-is-ordinary-repo-content"],
)
def test_upload_lands_at_its_relative_path(
    local_app: TestClient, path: str, name: str, payload: bytes
) -> None:
    project_id = create_project_full(local_app)
    _materialize_workspace(project_id)
    res = local_app.post(
        f"{API}/projects/{project_id}/workdir/files",
        headers=JSON,
        data={"path": path},
        files={"file": (name, payload, "application/octet-stream")},
    )
    assert res.status_code == 201, res.text
    assert res.json() == {
        "name": name,
        "path": path,
        "kind": "file",
        "size": len(payload),
    }
    assert (provisioned_dir(project_id) / path).read_bytes() == payload


def test_upload_before_the_workspace_exists_is_409(local_app: TestClient) -> None:
    project_id = create_project_full(local_app)

    res = local_app.post(
        f"{API}/projects/{project_id}/workdir/files",
        headers=JSON,
        data={"path": "config.yaml"},
        files={"file": ("config.yaml", b"x", "text/plain")},
    )

    assert res.status_code == 409, res.text
    # An early write would leave a non-empty-of-content target a fill
    # refuses. The eagerly-created app dir is the only thing there.
    workdir = provisioned_dir(project_id)
    assert [p.name for p in workdir.iterdir()] == [".pypsa-app"]


def _add_live_run(project_id: str, status: RunStatus = RunStatus.QUEUED) -> uuid.UUID:
    """A bare run row on the project, standing in for one in flight."""
    run_id = uuid.uuid4()
    with new_session() as db:
        db.add(
            Run(
                id=run_id,
                project_id=uuid.UUID(project_id),
                workflow="x",
                status=status,
            )
        )
        db.commit()
    return run_id


def _set_status(run_id: uuid.UUID, status: RunStatus) -> None:
    with new_session() as db:
        db.get(Run, run_id).status = status
        db.commit()


def _upload(client: TestClient, project_id: str, path: str = "in.txt"):
    return client.post(
        f"{API}/projects/{project_id}/workdir/files",
        headers=JSON,
        data={"path": path},
        files={"file": ("f", b"x", "text/plain")},
    )


@pytest.mark.parametrize("status", [RunStatus.QUEUED, RunStatus.RUNNING])
def test_upload_is_refused_while_a_run_is_live(
    local_app: TestClient, status: RunStatus
) -> None:
    project_id = create_project_full(local_app)
    _materialize_workspace(project_id)
    run_id = _add_live_run(project_id, status)

    res = _upload(local_app, project_id)

    assert res.status_code == 409, res.text
    body = res.json()
    assert body["code"] == "run_in_progress"
    assert body["run_id"] == str(run_id)
    assert str(run_id) in body["detail"]
    assert status.value in body["detail"]
    assert not (provisioned_dir(project_id) / "in.txt").exists()


@pytest.mark.parametrize("status", [RunStatus.COMPLETED, RunStatus.FAILED])
def test_upload_succeeds_once_the_run_is_terminal(
    local_app: TestClient, status: RunStatus
) -> None:
    project_id = create_project_full(local_app)
    _materialize_workspace(project_id)
    run_id = _add_live_run(project_id, RunStatus.RUNNING)
    assert _upload(local_app, project_id).status_code == 409

    _set_status(run_id, status)

    assert _upload(local_app, project_id).status_code == 201


def test_upload_succeeds_right_after_cancel(local_app: TestClient) -> None:
    project_id = create_project_full(local_app)
    _materialize_workspace(project_id)
    run_id = _add_live_run(project_id, RunStatus.RUNNING)
    with new_session() as db:
        run = db.get(Run, run_id)
        control.cancel_run(db, editor_access(run.project), run)

    assert _upload(local_app, project_id).status_code == 201


def test_a_run_on_another_project_does_not_block_upload(
    local_app: TestClient,
) -> None:
    project_id = create_project_full(local_app)
    other_id = create_project_full(local_app)
    _materialize_workspace(project_id)
    _add_live_run(other_id, RunStatus.RUNNING)

    assert _upload(local_app, project_id).status_code == 201


def test_upload_traversal_is_rejected(local_app: TestClient) -> None:
    project_id = create_project_full(local_app)
    _materialize_workspace(project_id)
    # The form path field is untouched by URL normalization.
    write = local_app.post(
        f"{API}/projects/{project_id}/workdir/files",
        headers=JSON,
        data={"path": "../evil.txt"},
        files={"file": ("evil.txt", b"x", "text/plain")},
    )
    assert write.status_code == 403


def test_write_workdir_file_writes_under_the_editor_gate(store_env) -> None:
    db, _user, project = store_env
    root = project_dir(project)

    entry = write_workdir_file(db, editor_access(project), "a/b.txt", "hello")

    assert entry.path == "a/b.txt"
    assert (root / "a" / "b.txt").read_text() == "hello"
    assert read_workdir_file(project, "a/b.txt", 2) == b"he"


def test_write_workdir_file_is_refused_under_a_live_run(store_env) -> None:
    db, _user, project = store_env
    root = project_dir(project)
    run = add_live_run(db, project, RunStatus.RUNNING)

    with pytest.raises(RunInProgressError) as refused:
        write_workdir_file(db, editor_access(project), "a.txt", "x")

    assert refused.value.run_id == run.id
    assert not (root / "a.txt").exists()


def test_the_refresh_route_is_gone(local_app: TestClient) -> None:
    project_id = create_project_full(local_app)

    res = local_app.post(
        f"{API}/projects/{project_id}/workdir/refresh", headers=JSON, json={}
    )

    assert res.status_code in (404, 405)


def test_a_write_fills_an_unfilled_project(unfilled_env) -> None:
    db, _user, project = unfilled_env

    write_workdir_file(db, editor_access(project), "notes.txt", "mine")

    assert source_state(db, project) == "filled"
    root = project_dir(project)
    assert (root / "Snakefile").exists()
    assert (root / "notes.txt").read_text() == "mine"


def _upload_to(client: TestClient, project) -> object:
    return client.post(
        f"/projects/{project.id}/workdir/files",
        headers=JSON,
        data={"path": "notes.txt"},
        files={"file": ("notes.txt", b"mine", "text/plain")},
    )


def test_an_upload_fills_an_unfilled_project(app: FastAPI, unfilled_env) -> None:
    db, _user, project = unfilled_env

    res = _upload_to(TestClient(app), project)

    assert res.status_code == 201, res.text
    assert source_state(db, project) == "filled"
    assert (project_dir(project) / "Snakefile").exists()


def test_an_upload_is_a_503_when_the_fill_fails(
    app: FastAPI, unfilled_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _user, project = unfilled_env

    with downloads_fail(monkeypatch):
        res = _upload_to(TestClient(app), project)

    assert res.status_code == 503, res.text
    assert source_state(db, project) == "unfilled"


# --- the history of a project through upload, turn, run and undo ---------

_TRACKED = {
    "Snakefile": "rule all:\n",
    "config.yaml": "clusters: 5\n",
    "notes.md": "one\n",
}


def _history_project(
    db: Session, user: User, tmp_path: Path, *, registered: bool
) -> tuple[Project, Path, str]:
    """Return a project, its workdir and the commit it is pinned at."""
    project = add_project(db, user)
    if registered:
        wd = tmp_path / "folder"
        wd.mkdir()
        git("init", "-b", "main", cwd=wd)
        for name, text in _TRACKED.items():
            (wd / name).write_text(text)
        git("add", ".", cwd=wd)
        git("commit", "-m", "init", cwd=wd)
        project.path = str(wd)
    else:
        project.workflow_url = WORKFLOW
        wd = clone_seeded(project, tmp_path, _TRACKED)
    project.workflow_sha = git("rev-parse", "HEAD", cwd=wd)
    db.commit()
    return project, wd, project.workflow_sha


@pytest.mark.parametrize("registered", [False, True], ids=["provisioned", "registered"])
async def test_an_upload_a_turn_with_a_run_and_its_undo_make_one_history(
    app: FastAPI,
    db: Session,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    registered: bool,
) -> None:
    user = admin_user(db)
    project, wd, pin = _history_project(db, user, tmp_path, registered=registered)
    access = editor_access(project, user)
    backend = add_backend(app, db)
    _terminal_backend(monkeypatch)
    before = checkout_state(wd) if registered else None

    upload_workdir_file(db, access, "notes.md", [b"uploaded\n"])

    session = add_session(db, user, project)
    prompt = add_prompt(db, session)
    reply = add_reply(db, prompt, TurnChanges(), status=MessageStatus.STREAMING)
    reply_id = reply.id
    commit_pending(project.id, user_id=user.id)
    sink = TurnSink(
        app.state.session_log,
        session.id,
        reply_id,
        parts=(),
        handover_line=lambda _: "",
        window=1000,
    )

    (wd / "config.yaml").write_text("clusters: 9\n")
    # The run tool stores the turn's record ahead of its dispatch.
    save_record(db, access, reply_id, own_paths("config.yaml").to_record())
    run = await dispatch_run(
        db,
        access=access,
        backend=backend,
        params=RunCreateParams(
            workflow=project.path or project.workflow_url,
            agent_session_id=session.id,
        ),
    )
    run_id = run.id
    # The run job starts its own event loop.
    assert await asyncio.to_thread(drain_jobs, kinds=("run",)) == 1

    (wd / "config.yaml").write_text("clusters: 11\n")
    changes = own_paths("config.yaml")
    changes.note_run(run_id)
    sink.put(ChangesRecorded(changes.to_record()))
    assert await sink.finish("complete")
    db.expire_all()
    assert db.get(Run, run_id).status is RunStatus.COMPLETED
    first_turn_commit = history.turn_commits(project, [reply_id])[0]
    run_commit = db.get(Run, run_id).git_sha
    assert git("rev-parse", f"{run_commit}^", cwd=wd) == first_turn_commit

    undo_turn(db, access, session.id, reply_id)

    db.expire_all()
    tip = history.tip(project)
    authors = git("log", "--reverse", "--format=%an", f"{pin}..{tip}", cwd=wd)
    assistant = history.ASSISTANT.name
    assert authors.splitlines() == [
        user.username,
        assistant,
        user.username,
        assistant,
        user.username,
    ]
    assert db.get(Run, run_id).git_sha == run_commit
    assert (wd / "notes.md").read_text() == "uploaded\n"
    assert (wd / "config.yaml").read_text() == "clusters: 5\n"

    upstream = wd if registered else tmp_path / "origin"
    clone = tmp_path / "clone"
    # A plain local clone would copy the app's commits too, reachable or not.
    git(
        "clone",
        "--no-local",
        "--branch",
        "main",
        str(upstream),
        str(clone),
        cwd=tmp_path,
    )
    res = TestClient(app).get(f"/projects/{project.id}/history/bundle")
    assert res.status_code == 200, res.text
    (tmp_path / "h.bundle").write_bytes(res.content)
    branch = "pypsa-app/proj"
    git("fetch", str(tmp_path / "h.bundle"), f"{branch}:{branch}", cwd=clone)
    fetched = git("log", "--reverse", "--format=%an", f"{pin}..{branch}", cwd=clone)
    assert fetched == authors
    assert git("rev-parse", branch, cwd=clone) == tip
    if registered:
        assert checkout_state(wd) == before
