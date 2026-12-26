"""End-to-end pin of a failed job's stored fields.

Each case folds event batches through `apply_events`, runs `enrich_failed_jobs`
on each batch's failures against a dict-backed fake backend, and reads the
`RunJob` row back: `error_message`, `cause`, `cause_class` and `traceback`.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING

from pypsa_app.backend.models import (
    Project,
    Run,
    RunJobCauseClass,
    RunStatus,
)
from pypsa_app.backend.services.runs.job_logs import TAIL_BYTES, enrich_failed_jobs
from pypsa_app.backend.services.runs.record import apply_events
from runner._events import JobError, RunEvent, Sacct, Section
from tests.support import evidence
from tests.support.events import TS, job_info, job_started
from tests.support.study import add_backend

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

WORKDIR = "/data/projects/p1"
BARE = "Error in rule solve:"
OOM = "MemoryError: out of memory"
SOLVER_CAUSE = (
    "ValueError: Optimization failed: Status: warning. "
    "Termination condition: infeasible"
)


class _Files:
    """The tail-reading slice of `ComputeBackend`, over relative paths."""

    def __init__(self, files: dict[str, str]) -> None:
        self.files = files

    async def workdir_relative(self, workdir: str, path: str) -> str | None:
        return path

    async def read_workdir_tail(
        self, workdir: str, path: str, limit: int
    ) -> str | None:
        return self.files.get(path)


def _run(db: Session, kind: str | None = "slurm-ssh") -> Run:
    project = Project(name="p")
    db.add(project)
    db.flush()
    backend_id = None
    if kind is not None:
        backend_id = add_backend(db, f"b-{uuid.uuid4().hex[:6]}", kind=kind).id
    run = Run(
        backend_id=backend_id,
        id=uuid.uuid4(),
        project_id=project.id,
        workflow="pypsa-eur",
        status=RunStatus.RUNNING,
    )
    db.add(run)
    db.commit()
    return run


def _job_error(**fields: object) -> JobError:
    defaults: dict[str, object] = {
        "ts": TS,
        "jobid": 1,
        "message": BARE,
        "exception": None,
        "traceback": None,
        "log": [],
        "external_jobid": None,
        "sections": [],
        "sacct": None,
    }
    return JobError(**{**defaults, **fields})


def _enriched(path: str, tail: str) -> str:
    return f"== tail of {path} (last {TAIL_BYTES} bytes) ==\n{tail}"


@dataclass(frozen=True)
class Case:
    batches: list[list[RunEvent]]
    error_message: str | None
    cause: str | None
    cause_class: RunJobCauseClass | None
    traceback: str | None
    files: dict[str, str] = field(default_factory=dict)


async def _stored(
    db: Session, case: Case, kind: str | None = "slurm-ssh"
) -> tuple[object, ...]:
    run = _run(db, kind)
    backend = _Files(case.files)
    for batch in case.batches:
        applied = apply_events(db, run, batch)
        await enrich_failed_jobs(backend, WORKDIR, applied.failures, kind)
        db.commit()
    db.expire_all()
    (job,) = db.get(Run, run.id).jobs
    return job.error_message, job.cause, job.cause_class, job.traceback


_SOLVER_LOG = [job_info(1), _job_error(log=["logs/a.log"])]

_PLUGIN_TAIL = evidence.RULE_LOG_OOM
_PLUGIN_SIZE = len(_PLUGIN_TAIL.encode())

_WRAPPER = (
    "CalledProcessError: Command 'python scripts/retrieve.py' "
    "returned non-zero exit status 1."
)
_GATEWAY_TIMEOUT = (
    "HTTPError: 504 Server Error: Gateway Time-out for url: "
    "https://zenodo.org/api/records/4767098\n"
)
_GATEWAY_TRACEBACK = (
    "Traceback (most recent call last):\n"
    '  File "scripts/retrieve.py", line 9, in <module>\n'
    f"requests.exceptions.{_GATEWAY_TIMEOUT}"
)


def _wrapped(tail: str) -> Case:
    """A shell rule that failed, with the reason only in its log."""
    size = len(tail.encode())
    return Case(
        batches=[
            [
                _job_error(
                    exception=_WRAPPER,
                    sections=[
                        Section(kind="rule-log", path="a.log", size=size, tail=tail)
                    ],
                )
            ]
        ],
        error_message=f"{_WRAPPER}\n{BARE}",
        cause=_WRAPPER,
        cause_class=RunJobCauseClass.EXTERNAL_TRANSIENT,
        traceback=f"== tail of a.log (last {size} of {size} bytes) ==\n{tail}",
    )


_OOM_THEN_LOG = [job_info(1), _job_error(exception=OOM, log=["logs/a.log"])]


_OOM_LOG = Case(
    batches=[_SOLVER_LOG],
    files={"logs/a.log": evidence.RULE_LOG_OOM},
    error_message=None,
    cause=None,
    cause_class=None,
    traceback=None,
)

CASES = {
    "exception-without-logs": Case(
        batches=[[job_info(1), _job_error(exception=OOM)]],
        error_message=f"{OOM}\n{BARE}",
        cause=OOM,
        cause_class=RunJobCauseClass.UNKNOWN,
        traceback=None,
    ),
    "log-tail-with-cause": Case(
        batches=[_SOLVER_LOG],
        files={"logs/a.log": evidence.RULE_LOG_SOLVER_INFEASIBLE},
        error_message=f"{SOLVER_CAUSE}\n{BARE}",
        cause=SOLVER_CAUSE,
        cause_class=RunJobCauseClass.SOLVER,
        traceback=_enriched("logs/a.log", evidence.RULE_LOG_SOLVER_INFEASIBLE),
    ),
    "log-tail-without-cause": Case(
        batches=[_SOLVER_LOG],
        files={"logs/a.log": evidence.RULE_LOG_NOISE},
        error_message=BARE,
        cause=None,
        cause_class=RunJobCauseClass.UNKNOWN,
        traceback=_enriched("logs/a.log", evidence.RULE_LOG_NOISE),
    ),
    "plugin-evidence": Case(
        batches=[
            [
                job_info(1),
                _job_error(
                    exception=OOM,
                    log=["logs/a.log"],
                    external_jobid="5346061",
                    sections=[
                        Section(
                            kind="rule-log",
                            path="logs/a.log",
                            size=_PLUGIN_SIZE,
                            tail=_PLUGIN_TAIL,
                        )
                    ],
                    sacct=Sacct(
                        state="OUT_OF_MEMORY", exit_code="0:125", reason="None"
                    ),
                ),
            ]
        ],
        error_message=f"{OOM}\n{BARE}",
        cause=OOM,
        cause_class=RunJobCauseClass.RESOURCE_KILL,
        traceback=(
            f"== tail of logs/a.log (last {_PLUGIN_SIZE} of {_PLUGIN_SIZE} bytes)"
            f" ==\n{_PLUGIN_TAIL}\n"
            "== scheduler verdict (sacct job 5346061) ==\n"
            "State: OUT_OF_MEMORY\nExitCode: 0:125\nReason: None"
        ),
    ),
    "plugin-noise-only": Case(
        batches=[
            [
                job_info(1),
                evidence.job_error_event(
                    1,
                    external_jobid=None,
                    sections=[("rule-log", "logs/a.log", evidence.RULE_LOG_NOISE)],
                    sacct=None,
                ),
            ]
        ],
        error_message="Error in rule solve: job 1 failed",
        cause=None,
        cause_class=RunJobCauseClass.UNKNOWN,
        traceback=(
            f"== tail of logs/a.log (last {len(evidence.RULE_LOG_NOISE.encode())}"
            f" of {len(evidence.RULE_LOG_NOISE.encode())} bytes) ==\n"
            f"{evidence.RULE_LOG_NOISE}"
        ),
    ),
    "no-exception-no-logs": Case(
        batches=[[job_info(1), _job_error()]],
        error_message=BARE,
        cause=None,
        cause_class=None,
        traceback=None,
    ),
    "replayed-drain-keeps-enrichment": Case(
        batches=[_SOLVER_LOG, _SOLVER_LOG],
        files={"logs/a.log": evidence.RULE_LOG_SOLVER_INFEASIBLE},
        error_message=f"{SOLVER_CAUSE}\n{BARE}",
        cause=SOLVER_CAUSE,
        cause_class=RunJobCauseClass.SOLVER,
        traceback=_enriched("logs/a.log", evidence.RULE_LOG_SOLVER_INFEASIBLE),
    ),
    "retry-clears-the-failed-attempt": Case(
        batches=[
            [
                job_info(1),
                _job_error(exception=OOM, log=["logs/a.log"]),
                job_started(1, ts=TS + timedelta(minutes=6)),
            ]
        ],
        files={"logs/a.log": evidence.RULE_LOG_SOLVER_INFEASIBLE},
        error_message=None,
        cause=None,
        cause_class=None,
        traceback=None,
    ),
    "exception-survives-a-tail-that-classifies-nothing": Case(
        batches=[_OOM_THEN_LOG],
        files={"logs/a.log": evidence.RULE_LOG_NOISE},
        error_message=f"{OOM}\n{BARE}",
        cause=OOM,
        cause_class=RunJobCauseClass.UNKNOWN,
        traceback=_enriched("logs/a.log", evidence.RULE_LOG_NOISE),
    ),
    "a-cause-in-the-tail-adds-no-second-head": Case(
        batches=[_OOM_THEN_LOG],
        files={"logs/a.log": evidence.RULE_LOG_SOLVER_INFEASIBLE},
        error_message=f"{OOM}\n{BARE}",
        cause=OOM,
        cause_class=RunJobCauseClass.SOLVER,
        traceback=_enriched("logs/a.log", evidence.RULE_LOG_SOLVER_INFEASIBLE),
    ),
    "wrapper-with-a-frameless-reason": _wrapped(_GATEWAY_TIMEOUT),
    "wrapper-with-a-traceback": _wrapped(_GATEWAY_TRACEBACK),
}


async def test_every_failure_shape_stores_its_fields(db: Session) -> None:
    for name, case in CASES.items():
        expected = (case.error_message, case.cause, case.cause_class, case.traceback)
        assert await _stored(db, case) == expected, name


async def test_only_a_slurm_backend_reads_the_oom_log_as_a_kill(db: Session) -> None:
    for kind, cause_class in [
        ("slurm-ssh", RunJobCauseClass.RESOURCE_KILL),
        ("local", RunJobCauseClass.UNKNOWN),
        (None, RunJobCauseClass.UNKNOWN),
    ]:
        _, _, stored_class, _ = await _stored(db, _OOM_LOG, kind)
        assert stored_class == cause_class, kind
