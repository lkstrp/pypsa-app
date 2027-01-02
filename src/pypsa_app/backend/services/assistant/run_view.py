"""Project-scoped run view for the assistant: status, live jobs, console tail.

Reads only the DB and app-side storage, never a compute backend.
"""

import uuid

from sqlalchemy.orm import Session

from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.models import Project, Run, RunJobStatus
from pypsa_app.backend.services.access.policy import Access
from pypsa_app.backend.services.access.resolve import (
    load_project_for_access,
    resolve_access,
)
from pypsa_app.backend.services.assistant.results import (
    AgentRunJob,
    AgentRunStatusResponse,
)
from pypsa_app.backend.services.runs import console
from pypsa_app.backend.services.runs.failures import status_failed_jobs

RECENT_JOBS = 10
MAX_NOT_APPLIED = 20
LOG_TAIL_WINDOW_BYTES = 64 * 1024
JOB_LOG_LINES = 200


MAX_ANCESTOR_STEPS = 32


def get_project_run(
    db: Session, access: Access, run_id: uuid.UUID, *, ancestors: bool = False
) -> Run:
    """Return the run, or a 404 when it is missing or on another project.

    With ``ancestors``, a run of a project this one was forked from counts too, given
    a role on that project.
    """
    run = db.get(Run, run_id)
    if run is not None:
        if run.project_id == access.project.id:
            return run
        ancestor = _ancestor_of(db, access.project, run) if ancestors else None
        if ancestor is not None:
            resolve_access(
                access.user,
                ancestor,
                not_found="Run not found",
                action="get_run_status",
                write=False,
            )
            return run
    msg = "Run not found"
    raise NotFoundError(msg)


def _ancestor_of(db: Session, project: Project, run: Run) -> Project | None:
    """Return the project holding ``run`` if ``project`` was forked from it."""
    seen = {project.id}
    current = project
    for _ in range(MAX_ANCESTOR_STEPS):
        parent_id = current.forked_from_id
        if parent_id is None or parent_id in seen:
            return None
        if run.project_id == parent_id:
            return load_project_for_access(db, parent_id)
        seen.add(parent_id)
        parent = db.get(Project, parent_id)
        if parent is None:
            return None
        current = parent
    return None


def build_run_view(
    run: Run, *, session_id: uuid.UUID, log_lines: int, job: int | None = None
) -> AgentRunStatusResponse:
    """Return the run's status, its running and recent jobs, a log tail or job log."""
    running = sorted(
        [job for job in run.jobs if job.status == RunJobStatus.RUNNING],
        key=lambda job: (job.started_at is None, job.started_at, job.snakemake_job_id),
    )
    done = [
        job
        for job in run.jobs
        if job.status in (RunJobStatus.COMPLETED, RunJobStatus.FAILED)
    ]
    done.sort(
        key=lambda job: (
            job.finished_at is not None,
            job.finished_at,
            job.snakemake_job_id,
        ),
        reverse=True,
    )
    log_tail = None
    if log_lines > 0:
        text = console.tail(run.id, LOG_TAIL_WINDOW_BYTES)
        log_tail = "\n".join(text.splitlines()[-log_lines:])
    job_log = None
    if job is not None:
        tagged = console.lines(run.id, job=job, tail=JOB_LOG_LINES)
        job_log = "\n".join(line.text for line in tagged)
    failed_jobs = status_failed_jobs(run)
    not_applied = run.files_not_applied
    return AgentRunStatusResponse(
        run_id=run.id,
        status=run.status,
        cancelling=run.cancelling,
        configfile=run.configfile,
        git_sha=run.git_sha,
        exit_code=run.exit_code,
        jobs_finished=run.jobs_finished,
        total_job_count=run.total_job_count,
        completed_at=run.completed_at,
        status_reason=run.status_reason,
        telemetry_missing=run.telemetry_missing,
        files_not_applied=not_applied and not_applied[:MAX_NOT_APPLIED],
        files_not_applied_count=None if not_applied is None else len(not_applied),
        delivery_note=run.delivery_note,
        error=run.error,
        failed_job=failed_jobs[0] if failed_jobs else None,
        failed_jobs=failed_jobs,
        running_jobs=[AgentRunJob.model_validate(job) for job in running],
        recent_jobs=[AgentRunJob.model_validate(job) for job in done[:RECENT_JOBS]],
        log_tail=log_tail,
        job_log=job_log,
        dispatched_by_session=run.agent_session_id == session_id,
    )
