"""Run routes: error and failed_job, logs, cancel and delete."""

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.database import new_session
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.jobs.queue import claim_job
from pypsa_app.backend.models import (
    Project,
    Run,
    RunJob,
    RunJobCache,
    RunJobCauseClass,
    RunJobStatus,
    RunLogState,
    RunStatus,
)
from pypsa_app.backend.services.runs import console
from runner._models import JobStatusResponse
from tests.backend.api.routes.runs.helpers import (
    _add_hpc_backend,
    add_local_backend,
    add_run,
)
from tests.support.fakes.compute import (
    FakeComputeBackend,
    install_fake_backend,
    install_in_process_backend,
)
from tests.support.statements import captured_statements
from tests.support.users import (
    add_project,
    admin_user,
)

# --- error/failed_job, app-side logs, jobs, cancel, delete ---------------


def test_get_run_jobs_returns_rows_aggregates_and_rulegraph(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    run.rulegraph = {"nodes": ["solve_network"]}
    db.commit()
    db.add(
        RunJob(
            run_id=run.id,
            snakemake_job_id=1,
            rule="solve_network",
            status=RunJobStatus.COMPLETED,
            wall_seconds=1.5,
            cache=RunJobCache.HIT,
            reason="Rule solve_network",
            outputs=["results/a.nc"],
        )
    )
    db.add(
        RunJob(
            run_id=run.id,
            snakemake_job_id=2,
            rule="solve_network",
            status=RunJobStatus.FAILED,
            cache=RunJobCache.STORED,
            inputs=["results/a.nc"],
            scheduler_job_id="5346061",
            cause_class=RunJobCauseClass.RESOURCE_KILL,
            cause="slurmstepd: oom_kill",
        )
    )
    db.commit()

    res = TestClient(app).get(f"/runs/{run.id}/jobs")

    assert res.status_code == 200
    body = res.json()
    assert [j["snakemake_job_id"] for j in body["jobs"]] == [1, 2]
    assert body["jobs"][0]["cache"] == "HIT"
    assert body["jobs"][0]["reason"] == "Rule solve_network"
    assert body["jobs"][1]["cache"] == "STORED"
    assert body["jobs"][1]["reason"] is None
    assert body["jobs"][1]["scheduler_job_id"] == "5346061"
    assert body["jobs"][1]["cause_class"] == "resource-kill"
    assert body["jobs"][1]["cause"] == "slurmstepd: oom_kill"
    assert [j["upstream"] for j in body["jobs"]] == [[], [1]]
    assert body["jobs"][0]["inputs"] == []
    assert body["jobs"][0]["outputs"] == ["results/a.nc"]
    assert body["jobs"][1]["inputs"] == ["results/a.nc"]
    assert all(
        not p.startswith("/")
        for j in body["jobs"]
        for p in (*j["inputs"], *j["outputs"])
    )
    assert len(body["rules"]) == 1
    assert body["rules"][0]["rule"] == "solve_network"
    assert body["rules"][0]["jobs"] == 2
    assert body["rules"][0]["completed"] == 1
    assert body["rules"][0]["failed"] == 1
    assert body["rules"][0]["cached"] == 1
    assert body["rulegraph"] == {"nodes": ["solve_network"]}


def test_run_logs_serve_every_format_with_the_log_state(
    app: FastAPI, db: Session
) -> None:
    """Only the console log and the row are read, with no backend and no job id."""
    project = add_project(db, admin_user(db))
    empty, run = add_run(db, project), add_run(db, project)
    text = "rule a:\n    jobid: 2\nplain\n"
    console.append(run.id, text)
    db.refresh(run)
    run.log_state = RunLogState.PARTIAL
    db.commit()
    lines = [
        '{"n":1,"text":"rule a:","job":2,"error":false}',
        '{"n":2,"text":"    jobid: 2","job":2,"error":false}',
        '{"n":3,"text":"plain","job":null,"error":false}',
    ]
    done = "event: done\ndata: \n\n"
    frames = "".join(f"data: {line}\n\n" for line in lines) + done
    client = TestClient(app)

    for query, media, body, nothing in [
        ("", "text/event-stream", frames, done),
        ("?format=text", "text/plain", text, ""),
        ("?format=json", "application/json", f"[{','.join(lines)}]", "[]"),
    ]:
        for run_id, state, expected in [
            (empty.id, "", nothing),
            (run.id, "partial", body),
        ]:
            res = client.get(f"/runs/{run_id}/logs{query}")
            assert res.status_code == 200, query
            assert res.headers["content-type"].startswith(media)
            assert res.headers["X-Log-State"] == state, query
            assert res.text == expected, query

    page = client.get(f"/runs/{run.id}/logs?format=json&before=3&limit=1")
    assert page.text == f"[{lines[1]}]"
    for query in ("limit=0", "limit=5001", "before=0"):
        assert client.get(f"/runs/{run.id}/logs?format=json&{query}").status_code == 422


def add_non_terminal_local_run(app: FastAPI, db: Session, project: Project) -> Run:
    """A RUNNING run on the local backend with its job open."""
    run = Run(
        id=uuid.uuid4(),
        backend_id=add_local_backend(app, db).id,
        project_id=project.id,
        workflow="https://example.invalid/wf",
        status=RunStatus.RUNNING,
    )
    db.add(run)
    queue.enqueue(db, "run", run.id, group_key=f"project:{project.id}")
    db.commit()
    return run


def test_cancel_of_an_already_failed_run_keeps_it_failed_and_stops_nothing(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project, status=RunStatus.FAILED)
    run.status_reason = "boom"
    db.commit()
    fake = install_fake_backend(FakeComputeBackend())

    res = TestClient(app).post(f"/runs/{run.id}/cancel")

    assert res.status_code == 200
    with new_session() as fresh:
        row = fresh.get(Run, run.id)
        assert row.status == RunStatus.FAILED
        assert row.status_reason == "boom"
    assert fake.cancelled == []
    assert queue.open_job(db, "stop", run.id) is None


def test_cancel_reads_no_job_rows(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    run = add_non_terminal_local_run(app, db, project)
    _add_job_rows(db, run.id, 5)

    with captured_statements() as statements:
        res = TestClient(app).post(f"/runs/{run.id}/cancel")

    assert res.status_code == 200
    assert statements.touching("run_jobs") == []


def test_cancel_of_a_claimed_run_sets_the_flag_and_reports_cancelling(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    run = add_non_terminal_local_run(app, db, project)
    assert claim_job(db, kinds=("run",), claimed_by=uuid.uuid4()) is not None
    db.commit()
    client = TestClient(app)
    assert client.get(f"/runs/{run.id}").json()["cancelling"] is False

    res = client.post(f"/runs/{run.id}/cancel")

    assert res.status_code == 200
    assert res.json()["message"] == "Run cancellation requested"
    body = client.get(f"/runs/{run.id}").json()
    assert body["status"] == "RUNNING"
    assert body["cancelling"] is True


def test_local_run_delete_of_a_non_terminal_run_closes_its_job(
    app: FastAPI, db: Session
) -> None:
    install_in_process_backend()
    project = add_project(db, admin_user(db))
    run = add_non_terminal_local_run(app, db, project)
    run_id = run.id
    _add_job_rows(db, run_id, 5)

    res = TestClient(app).delete(f"/runs/{run_id}")

    assert res.status_code == 200
    with new_session() as session:
        assert session.get(Run, run_id) is None
        assert queue.open_job(session, "run", run_id) is None
    assert _job_row_count(run_id) == 0


def test_cancel_settles_the_run_and_enqueues_the_backend_stop(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = add_project(db, admin_user(db))
    b = _add_hpc_backend(db)
    fake = install_fake_backend(
        FakeComputeBackend(statuses=[JobStatusResponse(job_id="x", state="running")]),
    )
    run = Run(
        id=uuid.uuid4(),
        backend_id=b.id,
        project_id=project.id,
        workflow="pypsa-eur",
        status=RunStatus.RUNNING,
    )
    db.add(run)
    db.commit()

    res = TestClient(app).post(f"/runs/{run.id}/cancel")

    assert res.status_code == 200
    db.refresh(run)
    assert run.status == RunStatus.CANCELLED
    assert run.completed_at is not None
    # The worker's `stop` job cancels the backend job, not the response.
    assert fake.cancelled == []
    stop = queue.open_job(db, "stop", run.id)
    assert stop is not None
    assert stop.group_key == f"run:{run.id}"


def test_delete_calls_the_backend_removes_job_rows_and_storage(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = add_project(db, admin_user(db))
    b = _add_hpc_backend(db)
    fake = install_fake_backend(
        FakeComputeBackend(
            statuses=[JobStatusResponse(job_id="x", state="exited", exit_code=0)]
        ),
    )
    run = Run(
        id=uuid.uuid4(),
        backend_id=b.id,
        project_id=project.id,
        workflow="pypsa-eur",
        status=RunStatus.COMPLETED,
    )
    db.add(run)
    db.commit()
    run_id = run.id
    db.add(
        RunJob(
            run_id=run_id,
            snakemake_job_id=1,
            rule="solve",
            status=RunJobStatus.COMPLETED,
        )
    )
    db.commit()
    console.append(run_id, "hello\n")
    storage_dir = console.local_path(run_id).parent
    assert storage_dir.is_dir()

    res = TestClient(app).delete(f"/runs/{run_id}")

    assert res.status_code == 200
    assert fake.deleted == [str(run_id)]
    with new_session() as s:
        assert s.get(Run, run_id) is None
        assert s.scalars(select(RunJob).where(RunJob.run_id == run_id)).all() == []
    assert not storage_dir.exists()


def _add_job_rows(db: Session, run_id: uuid.UUID, count: int) -> None:
    for jobid in range(count):
        db.add(
            RunJob(
                run_id=run_id,
                snakemake_job_id=jobid,
                rule="solve",
                status=RunJobStatus.FAILED if jobid == 0 else RunJobStatus.COMPLETED,
            )
        )
    db.commit()


def _job_row_count(run_id: uuid.UUID) -> int:
    with new_session() as s:
        return len(s.scalars(select(RunJob).where(RunJob.run_id == run_id)).all())


def test_delete_of_a_terminal_run_with_many_job_rows_leaves_none(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    run_id = run.id
    _add_job_rows(db, run_id, 20)
    assert _job_row_count(run_id) == 20

    with captured_statements() as statements:
        res = TestClient(app).delete(f"/runs/{run_id}")

    assert res.status_code == 200
    # The rows go through the schema's ON DELETE CASCADE, not one ORM DELETE each.
    assert statements.touching("run_jobs") == []
    assert _job_row_count(run_id) == 0
    with new_session() as s:
        assert s.get(Run, run_id) is None
