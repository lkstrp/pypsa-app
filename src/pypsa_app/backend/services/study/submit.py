"""Turning a gated bundle into a normal app run.

`submit_bundle` gates the study's draft, folds its changes onto the profile's
base config into the session's config draft, and dispatches a run linked to the
study through the pipeline every other run executes through. The `StudyRun` row
rides in the run's own commit.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import yaml
from sqlalchemy import func, select

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.models import Run, StudyRun, utcnow
from pypsa_app.backend.services.configs.service import (
    create_config,
    find_config,
    replace_draft,
)
from pypsa_app.backend.services.runs.dispatch import (
    RunCreateParams,
    dispatch_run,
    ensure_workdir,
    resolve_run_target,
)
from pypsa_app.backend.services.study.gate import gate
from pypsa_app.backend.services.study.lifecycle import open_study
from pypsa_app.backend.services.study.review import review_refusal
from pypsa_app.backend.services.study.run_spec import RunSpec, build_run_spec
from pypsa_app.backend.workdir.paths import project_dir

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession, Config, Project
    from pypsa_app.backend.services.access.policy import Access


@dataclass(frozen=True)
class Submitted:
    """The dispatched run, its spec and the study's submission count."""

    run: Run
    spec: RunSpec
    ordinal: int


def _leaf_sets(
    mapping: dict[Any, Any], prefix: tuple[str, ...] = ()
) -> list[dict[str, Any]]:
    """The mapping's leaves as `set` changes; lists and empty maps are leaves."""
    out: list[dict[str, Any]] = []
    for key, value in mapping.items():
        path = (*prefix, str(key))
        if isinstance(value, dict) and value:
            out.extend(_leaf_sets(value, path))
        else:
            out.append({"path": ".".join(path), "op": "set", "value": value})
    return out


def _study_config(
    db: Session, access: Access, project: Project, session: AgentSession
) -> Config:
    """The session's config, created on its first submit."""
    name = f"study-{str(session.id)[:8]}"
    try:
        return find_config(db, project, name)
    except NotFoundError:
        return create_config(db, access, name, None)


async def submit_bundle(
    db: Session,
    access: Access,
    session: AgentSession,
    *,
    backend: str | None,
    require_review: bool,
) -> Submitted:
    """Gate the study's draft, write its config draft and dispatch the run.

    A registered project runs in place, a provisioned one runs its pinned
    workflow. ``backend`` names the compute backend, or ``None`` for the
    default. A failing gate raises `UnprocessableError` with its fail lines and
    dispatches nothing. With `require_review`, a missing, stale or blocked
    review refuses the same way.
    """
    backend_row, workflow = resolve_run_target(db, access=access, backend_name=backend)
    project = access.project
    await ensure_workdir(project)

    study = open_study(db, session)
    gated = gate(db, study, project)
    if gated.bundle is None or gated.verdict.failed:
        raise UnprocessableError(gated.verdict.fail_lines())
    if require_review and (refusal := review_refusal(study)) is not None:
        raise UnprocessableError(refusal)
    bundle = gated.bundle
    spec = build_run_spec(
        project_dir(project), gated.profile, bundle, gated.reference_config
    )

    config = _study_config(db, access, project, session)
    overlay = yaml.safe_load(spec.config_text) or {}
    replace_draft(db, access, config, _leaf_sets(overlay), "assistant")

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
        config=config,
        author_kind="assistant",
        snakemake_args=spec.targets,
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
