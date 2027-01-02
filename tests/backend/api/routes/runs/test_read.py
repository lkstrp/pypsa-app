"""Run routes: detail payload, list shape, monitored flags and list visibility."""

import json
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.models import (
    AgentSession,
    ComputeBackendRow,
    LedgerEntry,
    LedgerKind,
    Meter,
    Project,
    ProjectRole,
    Run,
    RunInput,
    RunJob,
    RunJobCache,
    RunJobCauseClass,
    RunJobStatus,
    RunLogState,
    RunStatus,
    SnapshotCause,
    StoreSnapshot,
    User,
)
from pypsa_app.backend.services.assistant import monitors as monitors_module
from pypsa_app.backend.services.runs.compute import resolve
from pypsa_app.backend.services.runs.status import REASON_BUDGET
from tests.backend.api.routes.runs.helpers import (
    _add_hpc_backend,
    add_pinned_project,
    add_run,
)
from tests.support.settings import settings_override
from tests.support.statements import captured_statements
from tests.support.study import study_of
from tests.support.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    authenticate_as,
)

# ---------------------------------------------------------------------------
# Detail payload
# ---------------------------------------------------------------------------


def test_list_runs_shape(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)

    res = TestClient(app).get("/runs/")

    assert res.status_code == 200
    body = res.json()
    assert [r["id"] for r in body["data"]] == [str(run.id)]
    assert body["meta"]["total"] == 1
    assert body["meta"]["statuses"] == ["COMPLETED"]
    assert body["meta"]["workflows"] == ["pypsa-eur"]
    assert "owners" not in body["meta"]


def test_get_own_run(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)

    res = TestClient(app).get(f"/runs/{run.id}")

    assert res.status_code == 200
    body = res.json()
    assert body["id"] == str(run.id)
    assert body["status"] == "COMPLETED"
    assert "owner" not in body
    assert body["error"] is None
    assert body["failed_job"] is None
    assert body["backend"]["name"] == "local"
    assert "networks" not in body


def test_run_inputs_are_paged_by_path_with_totals(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    run, other = add_run(db, project), add_run(db, project)
    db.add_all(
        [
            RunInput(run_id=run.id, path="data/c", reason="dangling"),
            RunInput(run_id=run.id, path="data/a", size=5, hash="a" * 64),
            RunInput(run_id=run.id, path="data/b", size=7, hash="b" * 64),
            RunInput(run_id=other.id, path="data/z", size=100, hash="c" * 64),
        ]
    )
    db.commit()
    client = TestClient(app)

    first = client.get(f"/runs/{run.id}/inputs", params={"limit": 2}).json()
    rest = client.get(f"/runs/{run.id}/inputs", params={"offset": 2}).json()

    assert first == {
        "items": [
            {"path": "data/a", "size": 5, "hash": "a" * 64, "reason": None},
            {"path": "data/b", "size": 7, "hash": "b" * 64, "reason": None},
        ],
        "total": 3,
        "total_size": 12,
    }
    assert rest == {
        "items": [{"path": "data/c", "size": None, "hash": None, "reason": "dangling"}],
        "total": 3,
        "total_size": 12,
    }


def test_a_run_without_inputs_lists_none(app: FastAPI, db: Session) -> None:
    run = add_run(db, add_project(db, admin_user(db)))

    res = TestClient(app).get(f"/runs/{run.id}/inputs")

    assert res.json() == {"items": [], "total": 0, "total_size": 0}


@pytest.mark.parametrize(
    "params",
    [{"limit": 0}, {"limit": 10001}, {"offset": -1}, {"offset": 2**63}],
)
def test_run_inputs_refuse_a_page_out_of_bounds(
    app: FastAPI, db: Session, params: dict[str, int]
) -> None:
    run = add_run(db, add_project(db, admin_user(db)))

    res = TestClient(app).get(f"/runs/{run.id}/inputs", params=params)

    assert res.status_code == 422


def _spend(db: Session, run: Run, amount: int) -> None:
    user = add_user(db)
    db.add(
        LedgerEntry(
            user_id=user.id,
            project_id=run.project_id,
            kind=LedgerKind.USAGE,
            meter=Meter.EXEC,
            amount=-amount,
            quantity=1,
            source_kind="run",
            source_id=str(run.id),
        )
    )
    db.commit()


def test_run_cost_on_detail_and_list(app: FastAPI, db: Session) -> None:
    settings_override(billing={"exec_cpu_hour_rate": 0.5})
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    free = add_run(db, project)
    unpriced = add_run(db, project)
    _spend(db, run, 700)
    db.add(
        LedgerEntry(
            user_id=admin_user(db).id,
            project_id=project.id,
            kind=LedgerKind.USAGE,
            meter=Meter.COMPUTE,
            resource="slurm",
            unit="core_second",
            quantity=100,
            unit_price=0,
            amount=0,
            source_kind="run",
            source_id=str(unpriced.id),
            source_part="j1",
        )
    )
    db.commit()

    client = TestClient(app)

    costs = {
        str(run.id): {"amount": 700, "currency": "EUR", "unpriced": []},
        str(free.id): {"amount": 0, "currency": "EUR", "unpriced": []},
        str(unpriced.id): {"amount": 0, "currency": "EUR", "unpriced": ["slurm"]},
    }
    assert {i: client.get(f"/runs/{i}").json()["cost"] for i in costs} == costs
    listed = {r["id"]: r["cost"] for r in client.get("/runs/").json()["data"]}
    assert listed == costs


def test_runs_list_sorts_by_cost_in_both_directions(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    big, small, free = (str(add_run(db, project).id) for _ in range(3))
    _spend(db, db.get(Run, uuid.UUID(big)), 900)
    _spend(db, db.get(Run, uuid.UUID(small)), 100)
    client = TestClient(app)

    def order(direction: str) -> list[str]:
        res = client.get(f"/runs/?sort_by=cost&sort_dir={direction}")
        return [r["id"] for r in res.json()["data"]]

    assert order("asc") == [free, small, big]
    assert order("desc") == [big, small, free]


def test_run_cancelled_for_budget_is_a_server_flag(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    budget = add_run(db, project, status=RunStatus.CANCELLED)
    budget.status_reason = REASON_BUDGET
    plain = add_run(db, project, status=RunStatus.CANCELLED)
    plain.status_reason = "Cancelled by the user"
    failed = add_run(db, project, status=RunStatus.FAILED)
    failed.status_reason = REASON_BUDGET
    db.commit()

    client = TestClient(app)

    assert client.get(f"/runs/{budget.id}").json()["cancelled_for_budget"] is True
    assert client.get(f"/runs/{plain.id}").json()["cancelled_for_budget"] is False
    listed = {r["id"]: r for r in client.get("/runs/").json()["data"]}
    assert listed[str(budget.id)]["cancelled_for_budget"] is True
    assert listed[str(plain.id)]["cancelled_for_budget"] is False
    assert listed[str(failed.id)]["cancelled_for_budget"] is False


def test_run_core_seconds_sums_compute_and_exec_rows(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    bare = add_run(db, project)
    user = add_user(db)
    for meter, quantity in ((Meter.COMPUTE, 30), (Meter.EXEC, 12.5)):
        db.add(
            LedgerEntry(
                user_id=user.id,
                project_id=run.project_id,
                kind=LedgerKind.USAGE,
                meter=meter,
                unit="core_second",
                amount=-1,
                quantity=quantity,
                source_kind="run",
                source_id=str(run.id),
            )
        )
    db.commit()

    client = TestClient(app)

    assert client.get(f"/runs/{run.id}").json()["core_seconds"] == 42.5
    assert client.get(f"/runs/{bare.id}").json()["core_seconds"] is None


_FINISH = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def _failed_job(
    run: Run, jobid: int, finished_at: datetime | None, **fields: object
) -> RunJob:
    return RunJob(
        run_id=run.id,
        snakemake_job_id=jobid,
        rule=f"rule_{jobid}",
        status=RunJobStatus.FAILED,
        finished_at=finished_at,
        error_message=f"error {jobid}",
        **fields,
    )


def test_get_run_failed_job_is_the_null_finish_one_over_set_finishes(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project, status=RunStatus.FAILED)
    run.error = "solve_network failed"
    db.add(
        RunJob(
            run_id=run.id,
            snakemake_job_id=1,
            rule="done",
            status=RunJobStatus.COMPLETED,
            finished_at=None,
        )
    )
    db.add(_failed_job(run, 2, _FINISH))
    db.add(_failed_job(run, 3, _FINISH))
    db.add(
        _failed_job(
            run,
            4,
            None,
            wildcards={"clusters": "37"},
            traceback="Traceback ...",
            log_path="logs/rule_4.log",
            scheduler_job_id="991",
            cause_class=RunJobCauseClass.RESOURCE_KILL,
            cause="oom",
        )
    )
    db.commit()

    res = TestClient(app).get(f"/runs/{run.id}")

    assert res.status_code == 200
    assert res.json()["error"] == "solve_network failed"
    assert res.json()["failed_job"] == {
        "snakemake_job_id": 4,
        "rule": "rule_4",
        "wildcards": {"clusters": "37"},
        "error_message": "error 4",
        "traceback": "Traceback ...",
        "log_path": "logs/rule_4.log",
        "scheduler_job_id": "991",
        "cause_class": "resource-kill",
        "cause": "oom",
    }


_STOPPED = "The run exceeded the maximum allowed duration and was stopped"


def test_detail_and_list_row_carry_the_optional_columns(
    app: FastAPI, db: Session
) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    session = AgentSession(user_id=owner.id, project_id=project.id)
    db.add(session)
    db.commit()
    plain = add_run(db, project)
    full = add_run(db, project)
    full.study_id = study_of(db, project).id
    full.agent_session_id = session.id
    full.telemetry_missing = True
    db.commit()
    expected = {
        str(plain.id): {
            "study_id": None,
            "agent_session_id": None,
            "telemetry_missing": None,
        },
        str(full.id): {
            "study_id": str(full.study_id),
            "agent_session_id": str(session.id),
            "telemetry_missing": True,
        },
    }
    client = TestClient(app)

    rows = {r["id"]: r for r in client.get("/runs/").json()["data"]}
    for run_id, columns in expected.items():
        detail = client.get(f"/runs/{run_id}").json()
        assert {name: detail[name] for name in columns} == columns
        assert {name: rows[run_id][name] for name in columns} == columns


def test_the_detail_carries_what_the_run_stored(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    client = TestClient(app)
    idle = {"up_to_date": False, "jobs_computed": 0, "cache_hits": 0}
    for stored, expected in [
        (
            {},
            {
                "status_reason": None,
                "publish_conflicts": None,
                "log_state": None,
                "work": {"up_to_date": True, "jobs_computed": 0, "cache_hits": 0},
            },
        ),
        ({"status_reason": _STOPPED}, {"status_reason": _STOPPED}),
        ({"exit_code": 0}, {"exit_code": 0}),
        ({"publish_conflicts": ["b"]}, {"publish_conflicts": ["b"]}),
        ({"log_state": RunLogState.LIVE}, {"log_state": "live"}),
        ({"status": RunStatus.FAILED}, {"work": idle}),
        ({"telemetry_missing": True}, {"work": idle}),
        ({}, {"telemetry_dropped": 0}),
        ({"telemetry_dropped": 3}, {"telemetry_dropped": 3}),
    ]:
        run = add_run(db, project)
        for name, value in stored.items():
            setattr(run, name, value)
        db.commit()

        res = client.get(f"/runs/{run.id}")

        assert res.status_code == 200
        assert {name: res.json()[name] for name in expected} == expected, stored


def test_get_run_carries_the_conflicts_its_snapshot_recorded(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    db.add(
        StoreSnapshot(
            project_id=project.id,
            version=1,
            base_version=0,
            run_id=run.id,
            cause=SnapshotCause.RUN,
            conflicts=["results/a.csv"],
        )
    )
    db.commit()

    res = TestClient(app).get(f"/runs/{run.id}")

    assert res.json()["publish_conflicts"] == ["results/a.csv"]


def test_get_run_carries_what_its_delivery_left_out(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    run.files_not_applied = ["results/a.csv"]
    run.delivery_note = "The project folder is missing."
    db.commit()

    body = TestClient(app).get(f"/runs/{run.id}").json()

    assert body["files_not_applied"] == ["results/a.csv"]
    assert body["delivery_note"] == "The project folder is missing."


def _arm_monitor(db: Session, user: User, project: Project, run: Run) -> None:
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    monitors_module.arm_monitor(
        db,
        session=session,
        subject_id=run.id,
        name="run",
        message="watching the run",
    )


def test_list_shows_monitored_false_for_a_different_member(
    app: FastAPI, db: Session
) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    run = add_run(db, project)
    _arm_monitor(db, owner, project, run)
    other = add_user(db)
    add_member(db, project, other)
    authenticate_as(app, other)

    res = TestClient(app).get("/runs/")

    listed = {r["id"]: r["monitored"] for r in res.json()["data"]}
    assert listed[str(run.id)] is False


def test_get_run_monitored_matches_the_list_value(app: FastAPI, db: Session) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    run = add_run(db, project)
    _arm_monitor(db, owner, project, run)

    client = TestClient(app)
    detail = client.get(f"/runs/{run.id}").json()
    listed = {r["id"]: r["monitored"] for r in client.get("/runs/").json()["data"]}

    assert detail["monitored"] is True
    assert listed[str(run.id)] is True


def test_get_run_for_an_inflight_hpc_run_returns_the_row_without_touching_the_client(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GET must never touch the backend for an HPC run."""
    owner = admin_user(db)
    hpc_backend = _add_hpc_backend(db)
    project = add_pinned_project(db, owner, "https://example.invalid/wf.git")
    run = Run(
        id=uuid.uuid4(),
        backend_id=hpc_backend.id,
        project_id=project.id,
        workflow="pypsa-eur",
        status=RunStatus.RUNNING,
        total_job_count=9,
        jobs_finished=4,
    )
    db.add(run)
    db.commit()

    def _boom(_row: ComputeBackendRow, _project: uuid.UUID) -> None:
        msg = "get_run must not touch the backend for an HPC run"
        raise AssertionError(msg)

    resolve.resolver.install(_boom)

    res = TestClient(app).get(f"/runs/{run.id}")

    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "RUNNING"
    assert body["total_job_count"] == 9
    assert body["jobs_finished"] == 4


def test_a_malformed_filter_or_sort_is_422(app: FastAPI) -> None:
    client = TestClient(app)
    for params, fragment in [
        ({"filter_q": "not json"}, "Invalid filter_q"),
        ({"sort_by": "bogus"}, "Cannot sort by"),
    ]:
        res = client.get("/runs/", params=params)
        assert res.status_code == 422, params
        assert fragment in res.json()["detail"]


def test_a_filter_over_the_length_limit_is_422(app: FastAPI) -> None:
    client = TestClient(app)
    match_all = '{"type":"and","children":[]}'

    at_limit = client.get("/runs/", params={"filter_q": match_all.ljust(8000)})
    over = client.get("/runs/", params={"filter_q": match_all.ljust(8001)})

    assert at_limit.status_code == 200
    assert over.status_code == 422
    assert "at most 8000 characters" in str(over.json()["detail"])


def _workflow_in(count: int) -> dict[str, Any]:
    values = [f"w{i}" for i in range(count)]
    return {"type": "in", "field": "workflow", "values": values}


def _nodes(count: int) -> dict[str, Any]:
    """A tree of `count` nodes, with a `not` and an `or` among them."""
    leaves = [_workflow_in(1) for _ in range(count - 3)]
    return {
        "type": "not",
        "child": {"type": "and", "children": [{"type": "or", "children": leaves}]},
    }


@pytest.mark.parametrize(
    ("ast", "sentence"),
    [
        (_nodes(50), None),
        (_nodes(51), "A filter holds at most 50 conditions"),
        (_workflow_in(100), None),
        (_workflow_in(101), "A filter condition holds at most 100 values"),
    ],
    ids=["50-nodes", "51-nodes", "100-values", "101-values"],
)
def test_a_filter_is_limited_in_nodes_and_values(
    app: FastAPI, ast: dict[str, Any], sentence: str | None
) -> None:
    res = TestClient(app).get("/runs/", params={"filter_q": json.dumps(ast)})

    if sentence is None:
        assert res.status_code == 200
    else:
        assert res.status_code == 422
        assert res.json()["detail"] == sentence


def test_a_backend_filter_runs_no_separate_name_lookup(
    app: FastAPI, db: Session
) -> None:
    run = add_run(db, add_project(db, admin_user(db)))
    other = _add_hpc_backend(db)
    ast = {"type": "in", "field": "backend", "values": ["local", other.name] * 3}

    with captured_statements() as statements:
        res = TestClient(app).get("/runs/", params={"filter_q": json.dumps(ast)})

    assert res.status_code == 200
    assert [r["id"] for r in res.json()["data"]] == [str(run.id)]
    lookups = [
        sql
        for sql, _ in statements.touching("compute_backends")
        if "WHERE compute_backends.name" in sql
    ]
    assert lookups == []


def test_unknown_backend_names_among_known_ones_match_nothing(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    elsewhere = add_run(db, project)
    elsewhere.backend_id = _add_hpc_backend(db).id
    db.commit()
    ast = {"type": "in", "field": "backend", "values": ["local", "zeta", "alpha"]}

    res = TestClient(app).get("/runs/", params={"filter_q": json.dumps(ast)})

    assert res.status_code == 200
    assert [r["id"] for r in res.json()["data"]] == [str(run.id)]


@pytest.mark.parametrize("negated", [False, True], ids=["plain", "negated"])
def test_a_hidden_backend_name_filters_like_an_unknown_one(
    app: FastAPI, db: Session, *, negated: bool
) -> None:
    hidden = _add_hpc_backend(db)
    hidden.restricted = True
    db.commit()
    member = add_user(db)
    project = add_project(db, member)
    own = add_run(db, project)
    own.backend_id = _add_hpc_backend(db).id
    foreign = add_run(db, add_project(db, add_user(db)))
    foreign.backend_id = hidden.id
    db.commit()
    authenticate_as(app, member)
    client = TestClient(app)

    def answer(name: str) -> tuple[int, dict[str, Any]]:
        ast: dict[str, Any] = {"type": "in", "field": "backend", "values": [name]}
        if negated:
            ast = {"type": "not", "child": ast}
        res = client.get("/runs/", params={"filter_q": json.dumps(ast)})
        return res.status_code, res.json()

    status, body = answer(hidden.name)
    assert status == 200
    assert [r["id"] for r in body["data"]] == ([str(own.id)] if negated else [])
    assert answer("no-such-backend") == (status, body)


# ---------------------------------------------------------------------------
# Listing
# ---------------------------------------------------------------------------


def test_list_shows_member_and_instance_visible_projects_only(
    app: FastAPI, db: Session
) -> None:
    caller = add_user(db)
    member_project = add_project(db, add_user(db), name="member")
    add_member(db, member_project, caller, ProjectRole.VIEWER)
    add_run(db, member_project, workflow="mine")
    open_project = add_project(db, add_user(db), instance_visible=True, name="open")
    add_run(db, open_project, workflow="open-run")
    private_project = add_project(db, add_user(db), name="private")
    add_run(db, private_project, workflow="hidden")
    authenticate_as(app, caller)

    res = TestClient(app).get("/runs/")

    assert res.status_code == 200
    body = res.json()
    assert {r["workflow"] for r in body["data"]} == {"mine", "open-run"}
    # The filter dropdowns are scoped by the same predicate as the rows.
    assert set(body["meta"]["workflows"]) == {"mine", "open-run"}


def test_admin_ordinary_list_is_the_same_as_a_members(
    app: FastAPI, db: Session
) -> None:
    """The ordinary list has no admin bypass, a private project stays hidden
    even from an admin who is not a member of it."""
    add_run(db, add_project(db, add_user(db), name="private"), workflow="hidden")

    res = TestClient(app).get("/runs/")

    assert res.status_code == 200
    assert res.json()["data"] == []


_NOT_A_YAML = (
    '{"type":"not","child":{"type":"in","field":"configfile","values":["a.yaml"]}}'
)


def test_the_list_filters_by_project_and_by_an_empty_field(
    app: FastAPI, db: Session
) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    runs = {
        "with": add_run(db, project),
        "without": add_run(db, project),
        "elsewhere": add_run(db, add_project(db, owner, name="other")),
    }
    runs["with"].configfile = "a.yaml"
    db.commit()
    names = {str(run.id): name for name, run in runs.items()}
    in_project = f'{{"type":"in","field":"project","values":["{project.id}"]}}'
    client = TestClient(app)

    # A run without a config file is not a run of a.yaml.
    for filter_q, expected in [
        (in_project, {"with", "without"}),
        (_NOT_A_YAML, {"without", "elsewhere"}),
        (f'{{"type":"not","child":{_NOT_A_YAML}}}', {"with"}),
    ]:
        res = client.get("/runs/", params={"filter_q": filter_q})
        assert res.status_code == 200, filter_q
        assert {names[r["id"]] for r in res.json()["data"]} == expected, filter_q


def test_list_does_not_query_jobs_or_networks_per_row(
    app: FastAPI, db: Session
) -> None:
    """``RunListResponse.data`` is ``RunSummary``, which never serializes jobs,
    so a run with many job rows must not cost the list an extra per-row query."""
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    for i in range(20):
        db.add(
            RunJob(
                run_id=run.id,
                snakemake_job_id=i,
                rule="solve_network",
                status=RunJobStatus.COMPLETED,
            )
        )
    db.commit()

    with captured_statements() as statements:
        res = TestClient(app).get("/runs/")

    assert res.status_code == 200
    assert [r["id"] for r in res.json()["data"]] == [str(run.id)]
    assert statements.touching("run_jobs") == []


def _run_with_job_rows(db: Session, status: RunStatus = RunStatus.FAILED) -> Run:
    run = add_run(db, add_project(db, admin_user(db)), status=status)
    for jobid in range(5):
        db.add(
            RunJob(
                run_id=run.id,
                snakemake_job_id=jobid,
                rule="solve_network",
                status=RunJobStatus.FAILED if jobid == 2 else RunJobStatus.COMPLETED,
            )
        )
    db.commit()
    return run


def test_a_run_route_reads_the_job_rows_only_when_it_shows_them(
    app: FastAPI, db: Session
) -> None:
    run = _run_with_job_rows(db)
    client = TestClient(app)

    # The detail reads the earliest failed job and one count for the work summary.
    # The config routes are 404 without a snapshot, after they loaded the run.
    for suffix, status, reads in [
        ("", 200, 2),
        ("/jobs", 200, 1),
        ("/config", 404, 0),
        ("/config/deviations", 404, 0),
        ("/logs", 200, 0),
    ]:
        with captured_statements() as statements:
            res = client.get(f"/runs/{run.id}{suffix}")

        assert res.status_code == status, suffix
        assert len(statements.touching("run_jobs")) == reads, suffix


def test_jobs_carry_workdir_relative_files_and_edges(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    db.add(
        RunJob(
            run_id=run.id,
            snakemake_job_id=1,
            rule="prepare",
            status=RunJobStatus.COMPLETED,
            inputs=["/etc/abs.csv", "../outside.csv", "./raw/in.csv"],
            outputs=["./results/b.nc", "results/a.nc", "/tmp/abs.out"],
        )
    )
    db.add(
        RunJob(
            run_id=run.id,
            snakemake_job_id=2,
            rule="solve",
            status=RunJobStatus.COMPLETED,
            inputs=["results/b.nc", "results/a.nc"],
            outputs=["results/solved.nc"],
        )
    )
    db.commit()

    res = TestClient(app).get(f"/runs/{run.id}/jobs")

    assert res.status_code == 200
    assert res.json()["graph_truncated"] is False
    first, second = res.json()["jobs"]
    assert first["inputs"] == ["raw/in.csv"]
    assert first["outputs"] == ["results/b.nc", "results/a.nc"]
    assert first["upstream"] == []
    assert first["upstream_edges"] == []
    assert second["upstream"] == [1]
    assert second["upstream_edges"] == [
        {"job": 1, "path": "results/a.nc"},
        {"job": 1, "path": "results/b.nc"},
    ]


@pytest.mark.parametrize(
    ("stored", "returned"),
    [
        ("./logs/a.log", "logs/a.log"),
        ("../x", None),
        ("/abs/x", None),
        ("logs/../../x", None),
        (None, None),
    ],
)
def test_jobs_return_only_a_log_path_inside_the_workdir(
    app: FastAPI, db: Session, stored: str | None, returned: str | None
) -> None:
    run = add_run(db, add_project(db, admin_user(db)))
    db.add(
        RunJob(
            run_id=run.id,
            snakemake_job_id=1,
            rule="solve",
            status=RunJobStatus.COMPLETED,
            log_path=stored,
        )
    )
    db.commit()

    res = TestClient(app).get(f"/runs/{run.id}/jobs")

    assert res.status_code == 200
    assert res.json()["jobs"][0]["log_path"] == returned


# ---------------------------------------------------------------------------
# Run work summary
# ---------------------------------------------------------------------------


def test_run_work_counts_hits_and_computed_apart(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    for job_id, status, cache in [
        (1, RunJobStatus.COMPLETED, None),
        (2, RunJobStatus.COMPLETED, RunJobCache.STORED),
        (3, RunJobStatus.COMPLETED, RunJobCache.HIT),
        (4, RunJobStatus.RUNNING, None),
    ]:
        db.add(
            RunJob(
                run_id=run.id,
                snakemake_job_id=job_id,
                rule="r",
                status=status,
                cache=cache,
            )
        )
    db.commit()

    work = TestClient(app).get(f"/runs/{run.id}").json()["work"]

    assert work == {"up_to_date": False, "jobs_computed": 2, "cache_hits": 1}


def test_the_run_list_leaves_the_run_arguments_unread(
    app: FastAPI, db: Session
) -> None:
    run = add_run(db, add_project(db, admin_user(db)))
    run.snakemake_args = ["--forceall"]
    db.commit()
    client = TestClient(app)

    with captured_statements() as statements:
        res = client.get("/runs/")

    assert [r["id"] for r in res.json()["data"]] == [str(run.id)]
    assert statements.touching("runs")
    # The total's COUNT names every column in its subquery but reads none.
    assert [
        sql
        for sql, _ in statements.touching("snakemake_args")
        if not sql.startswith("SELECT count(*)")
    ] == []
    assert client.get(f"/runs/{run.id}").json()["snakemake_args"] == ["--forceall"]
