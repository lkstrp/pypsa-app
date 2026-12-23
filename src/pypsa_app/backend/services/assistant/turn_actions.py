"""What a turn's tools do to the session's project, as services over its ``Access``.

Writes open with the editor requirement, and run, workflow and bundle starts arm
the session's monitor over what they started.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import TYPE_CHECKING

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import MonitorKind, ProjectRole
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.assistant.monitors import (
    WORKFLOW_CLONE_NAME,
    arm_by_subject,
    arm_monitor,
    monitor_run_status,
    to_response,
)
from pypsa_app.backend.services.assistant.results import (
    AgentBundleSubmitResponse,
    AgentLiveRunResponse,
    AgentRunCancelResponse,
    AgentRunCreatedResponse,
    AgentRunStatusResponse,
    AgentWorkflowClonedResponse,
)
from pypsa_app.backend.services.assistant.run_view import (
    build_run_view,
    get_project_run,
)
from pypsa_app.backend.services.projects.workflow import clone_project_workflow
from pypsa_app.backend.services.runs import control
from pypsa_app.backend.services.runs.dispatch import (
    RunCreateParams,
    dispatch_run,
    resolve_run_target,
)
from pypsa_app.backend.services.runs.live import live_run, run_label
from pypsa_app.backend.services.study.submit import submit_bundle

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession
    from pypsa_app.backend.schemas.agent import MonitorResponse
    from pypsa_app.backend.services.access.policy import Access

logger = logging.getLogger(__name__)

CONFIGFILE_MAX = 512
MONITOR_TIMEOUT_MAX = 7200


def _check_text(name: str, value: str, *, longest: int, shortest: int = 0) -> None:
    if not shortest <= len(value) <= longest:
        msg = f"{name} must be {shortest} to {longest} characters, got {len(value)}"
        raise UnprocessableError(msg)


async def start_session_run(
    db: Session,
    access: Access,
    session: AgentSession,
    *,
    configfile: str,
    targets: list[str] | None,
    snakemake_args: list[str] | None,
    backend: str | None,
) -> AgentRunCreatedResponse:
    """Dispatch a run in the session's project workdir.

    The run is in place for a registered project, and the session's monitor is armed
    over it.
    """
    require(access, ProjectRole.EDITOR)
    _check_text("configfile", configfile, shortest=1, longest=CONFIGFILE_MAX)
    # JobCreate has no targets field, so targets ride snakemake_args behind a "--".
    args = ((snakemake_args or []) + (["--", *targets] if targets else [])) or None
    run_backend, workflow = resolve_run_target(
        db,
        access=access,
        backend_name=backend,
    )
    params = RunCreateParams(
        workflow=workflow,
        configfile=configfile,
        snakemake_args=args,
        agent_session_id=session.id,
    )
    run = await dispatch_run(db, access=access, backend=run_backend, params=params)
    monitor = arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name=configfile,
        message=f"Started run {run.id} ({configfile}).",
    )
    logger.info(
        "Agent run created",
        extra={"run_id": str(run.id), "created_by": access.user.username},
    )
    return AgentRunCreatedResponse(
        run_id=run.id, status=run.status, name=configfile, monitor_id=monitor.id
    )


def session_run_view(
    db: Session,
    access: Access,
    session: AgentSession,
    run_id: uuid.UUID,
    *,
    log_lines: int,
    job: int | None = None,
) -> AgentRunStatusResponse:
    """Status of a run on the session's project, read from the DB only.

    Never calls the backend. A run on another project is a 404, as a missing one is.
    """
    run = get_project_run(db, access.project, run_id, ancestors=True)
    return build_run_view(run, session_id=session.id, log_lines=log_lines, job=job)


async def cancel_session_run_action(
    db: Session, access: Access, session: AgentSession, run_id: uuid.UUID
) -> AgentRunCancelResponse:
    """Cancel a run this session dispatched, a 403 for any other run.

    A run a worker holds only gets the cancel flag and answers ``cancelling``.
    A cancel that settles the row enqueues a ``stop`` job, which stops the backend
    job.
    """
    require(access, ProjectRole.EDITOR)
    run = get_project_run(db, access.project, run_id)
    outcome = control.cancel_session_run(db, access, run, session.id)
    if outcome is not None:
        message = (
            "Agent run cancelled"
            if outcome.settled
            else "Agent run cancellation requested"
        )
        logger.info(message, extra={"run_id": str(run.id)})
    return AgentRunCancelResponse(
        run_id=run.id,
        status=run.status,
        cancelled=outcome is not None,
        cancelling=outcome is not None and not outcome.settled,
    )


async def clone_session_workflow(
    db: Session,
    access: Access,
    session: AgentSession,
    *,
    workflow: str | None,
    ref: str | None,
) -> AgentWorkflowClonedResponse:
    """Clone the session project's workflow into its workdir in the background."""
    require(access, ProjectRole.EDITOR)
    await clone_project_workflow(db, access, workflow, ref)
    monitor = arm_monitor(
        db,
        session=session,
        kind=MonitorKind.CLONE,
        subject_id=access.project.id,
        name=WORKFLOW_CLONE_NAME,
        message="Started workflow clone.",
    )
    return AgentWorkflowClonedResponse(monitor_id=monitor.id)


async def submit_session_bundle(
    db: Session,
    access: Access,
    session: AgentSession,
    *,
    backend: str | None,
    require_review: bool,
) -> AgentBundleSubmitResponse:
    """Gate the open study's bundle and dispatch it as a study run.

    The model and every input are read off the study row. ``backend`` names the
    compute backend, or ``None`` for the default.
    """
    require(access, ProjectRole.EDITOR)
    submitted = await submit_bundle(
        db, access, session, backend=backend, require_review=require_review
    )
    run = submitted.run
    name = f"bundle-o{submitted.ordinal}"
    monitor = arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name=name,
        message=f"Submitted bundle run {run.id} ({name}).",
    )
    logger.info(
        "Agent bundle submitted",
        extra={"run_id": str(run.id), "created_by": access.user.username},
    )
    return AgentBundleSubmitResponse(
        run_id=run.id,
        name=name,
        status=run.status,
        configfile=run.configfile or "",
        targets=submitted.spec.targets,
        monitor_id=monitor.id,
    )


def arm_session_monitor(
    db: Session,
    access: Access,
    session: AgentSession,
    *,
    subject_id: uuid.UUID,
    timeout: int | None,
) -> MonitorResponse:
    """Arm a watch over a project run the session did not start.

    A task the caller queued in an earlier turn works too. ``timeout`` is in seconds.
    """
    require(access, ProjectRole.EDITOR)
    if timeout is not None and not 1 <= timeout <= MONITOR_TIMEOUT_MAX:
        msg = f"timeout must be 1 to {MONITOR_TIMEOUT_MAX} seconds, got {timeout}"
        raise UnprocessableError(msg)
    monitor = arm_by_subject(
        db,
        access=access,
        session=session,
        subject_id=subject_id,
        timeout=timedelta(seconds=timeout) if timeout is not None else None,
    )
    return to_response(monitor, monitor_run_status(db, monitor))


def session_live_run(db: Session, session: AgentSession) -> AgentLiveRunResponse:
    """Return the run blocking workdir writes on the session's project, if any."""
    run = live_run(db, session.project)
    if run is None:
        return AgentLiveRunResponse(
            run_id=None, status=None, name=None, cancellable=False
        )
    return AgentLiveRunResponse(
        run_id=run.id,
        status=run.status.value,
        name=run_label(run),
        cancellable=run.agent_session_id == session.id,
    )
