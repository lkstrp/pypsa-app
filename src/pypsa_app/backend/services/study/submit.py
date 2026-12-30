"""Turning a gated bundle into a normal app run.

`submit_bundle` gates the study's draft, folds its changes onto the profile's
base config, and dispatches a run of that text, linked to the study, through the
pipeline every other run executes through. The `StudyRun` row rides in the run's
own transaction.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import func, select
from starlette.concurrency import run_in_threadpool

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import Run, StudyRun, utcnow
from pypsa_app.backend.services.runs.dispatch import (
    RunCreateParams,
    dispatch_run,
    ensure_workdir,
    resolve_run_target,
)
from pypsa_app.backend.services.runs.folder import run_folder_for
from pypsa_app.backend.services.study.gate import gate
from pypsa_app.backend.services.study.lifecycle import open_study
from pypsa_app.backend.services.study.review import review_refusal
from pypsa_app.backend.services.study.run_spec import RunSpec, build_run_spec
from pypsa_app.backend.workdir.paths import project_dir, run_config_path

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession
    from pypsa_app.backend.services.access.policy import Access


@dataclass(frozen=True)
class Submitted:
    """The dispatched run, its spec and the study's submission count."""

    run: Run
    spec: RunSpec
    ordinal: int


async def submit_bundle(
    db: Session,
    access: Access,
    session: AgentSession,
    *,
    backend: str | None,
    require_review: bool,
) -> Submitted:
    """Gate the study's draft, fold its config and dispatch the run.

    A registered project runs in place, a provisioned one runs its pinned
    workflow. ``backend`` names the compute backend, or ``None`` for the
    default. A failing gate raises `UnprocessableError` with its fail lines and
    dispatches nothing. With `require_review`, a missing, stale or blocked
    review refuses the same way.
    """
    backend_row, workflow = await run_in_threadpool(
        resolve_run_target, db, access=access, backend_name=backend
    )
    project = access.project
    await ensure_workdir(db, project)

    study = open_study(db, session)
    # The gate can snapshot the project's files through git, and a reference reads
    # the Katalog over HTTP.
    gated = await run_in_threadpool(gate, db, study, project)
    if gated.bundle is None or gated.verdict.failed:
        raise UnprocessableError(gated.verdict.fail_lines())
    config = gated.config_to_fold()
    reference = gated.reference.run if gated.reference is not None else None
    if require_review and (refusal := review_refusal(study, reference)) is not None:
        raise UnprocessableError(refusal)
    bundle = gated.bundle
    spec = build_run_spec(project_dir(project), gated.profile, bundle, config)

    run_id = uuid.uuid4()
    study_run = StudyRun(
        run_id=run_id,
        study_id=study.id,
        bundle=study.bundle,
        verify=[network.model_dump(mode="json") for network in spec.verify],
        trigger=bundle.trigger.kind if bundle.trigger is not None else None,
        review=study.review,
        submitted_at=utcnow(),
    )
    params = RunCreateParams(
        workflow=workflow,
        configfile=run_config_path(run_id),
        config_text=spec.config_text,
        name=run_folder_for(project, spec.config_text),
        # "--" ends the options, so no target is read as one.
        snakemake_args=["--", *spec.targets] if spec.targets else [],
        agent_session_id=session.id,
        run_id=run_id,
        study_run=study_run,
    )
    run = await dispatch_run(db, access=access, backend=backend_row, params=params)

    ordinal = db.execute(
        select(func.count()).select_from(StudyRun).where(StudyRun.study_id == study.id)
    ).scalar_one()
    return Submitted(run=run, spec=spec, ordinal=ordinal)


__all__ = ["Submitted", "submit_bundle"]
