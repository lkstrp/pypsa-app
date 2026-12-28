"""Preparing a run of the change stage: the study's own config, checked and linked.

The config is the file the study wrote in the checkout. The `StudyRun` row has an
empty bundle and no review, which is what marks a change run.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import yaml
from starlette.concurrency import run_in_threadpool

from knowledge import GENERIC_CONFIG, KnowledgeError
from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import ProjectRole, StudyRun, utcnow
from pypsa_app.backend.schemas.study import VerifyNetwork
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.runs.config_snapshot import read_run_config
from pypsa_app.backend.services.runs.dispatch import ensure_workdir
from pypsa_app.backend.services.runs.folder import writes_many_folders
from pypsa_app.backend.services.study.checks.changed_keys import check_changed_keys
from pypsa_app.backend.services.study.checks.reference import check_reference
from pypsa_app.backend.services.study.lifecycle import open_study_of
from pypsa_app.backend.services.study.run_spec import (
    render_templates,
    run_folder,
    run_targets,
    verify_pairs,
)
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.backend.workflows.config import (
    deep_merge,
    effective_config,
    is_oversized,
    load_yaml,
)
from pypsa_app.backend.workflows.profile import knowledge_for, profile_for_project

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

    from knowledge import Knowledge
    from pypsa_app.backend.models import AgentSession, Project
    from pypsa_app.backend.services.access.policy import Access
    from pypsa_app.backend.workflows.profile import WorkflowProfile


@dataclass(frozen=True)
class ChangeRun:
    """What dispatching a change run needs, the row included."""

    study_run: StudyRun
    run_id: uuid.UUID
    config_text: str
    targets: list[str]


async def prepare_change_run(
    db: Session,
    access: Access,
    session: AgentSession,
    *,
    configfile: str,
    reference: str | None,
    targets: list[str] | None,
) -> ChangeRun:
    """Check the study's config and derive the networks its run must solve.

    `reference` names the registered run the study starts from, without it the
    project's own config is compared against. Nothing is written: the row rides in
    the run's own commit. Every refusal is an `UnprocessableError`.
    """
    require(access, ProjectRole.EDITOR)
    project = access.project
    study = open_study_of(db, session.id)
    if study is None:
        msg = "there is no open study to link the run to"
        raise UnprocessableError(msg)
    profile = profile_for_project(project)
    knowledge = None if project.model_id is None else knowledge_for(project.model_id)
    reference_config = _reference_config(knowledge, reference)
    # The key check only warns on a cold workdir.
    await ensure_workdir(db, project)
    # Read once, so the text checked is the text dispatched.
    text = await run_in_threadpool(read_run_config, project, configfile)
    config = _mapping(configfile, text)
    await run_in_threadpool(_refuse_workflow_config, project, profile, configfile)

    verdict = await run_in_threadpool(
        check_changed_keys, project, profile, reference_config, config
    )
    if verdict.failed:
        raise UnprocessableError(verdict.fail_lines())

    config_text, targets, verify = await run_in_threadpool(
        _render, project, profile, knowledge, text or "", config, targets
    )
    run_id = uuid.uuid4()
    study_run = StudyRun(
        run_id=run_id,
        study_id=study.id,
        bundle={},
        verify=[network.model_dump(mode="json") for network in verify],
        trigger=None,
        review=None,
        submitted_at=utcnow(),
    )
    return ChangeRun(study_run, run_id, config_text, targets)


def _reference_config(
    knowledge: Knowledge | None, reference: str | None
) -> dict[str, Any]:
    if reference is None:
        return {}
    if knowledge is None:
        msg = f"reference '{reference}': no knowledge base covers this workflow"
        raise UnprocessableError(msg)
    try:
        return knowledge.run_config_mapping(reference)
    except KnowledgeError as e:
        msg = f"reference '{reference}': {e}"
        raise UnprocessableError(msg) from e


def _mapping(configfile: str, text: str | None) -> dict[str, Any]:
    try:
        config = load_yaml(text or "") or {}
    except (ValueError, yaml.YAMLError) as e:
        msg = f"the config file {configfile} is not valid YAML: {e}"
        raise UnprocessableError(msg) from e
    if not isinstance(config, dict):
        msg = f"the config file {configfile} must hold a mapping"
        raise UnprocessableError(msg)
    if is_oversized(config):
        msg = f"the config file {configfile} is too large with its aliases written out"
        raise UnprocessableError(msg)
    return config


def _refuse_workflow_config(
    project: Project, profile: WorkflowProfile | None, configfile: str
) -> None:
    """Refuse the workflow's own config files, which the key check compares against."""
    layout = profile.config if profile is not None else GENERIC_CONFIG
    workdir = project_dir(project)
    own = {(workdir / rel).resolve() for rel in (*layout.defaults, *layout.installed)}
    if (workdir / configfile).resolve() in own:
        msg = (
            f"{configfile} is the workflow's own config: write the study's config "
            "as a file of its own, such as config/study/<name>.yaml"
        )
        raise UnprocessableError(msg)


def _render(
    project: Project,
    profile: WorkflowProfile | None,
    knowledge: Knowledge | None,
    text: str,
    config: dict[str, Any],
    targets: list[str] | None,
) -> tuple[str, list[str], list[VerifyNetwork]]:
    """Return the config text to run, the targets and the networks to verify."""
    workdir: Path = project_dir(project)
    if profile is not None and profile.run.base_config:
        # As bundles do, so the app's solver applies where the study names none.
        config = deep_merge(profile.run.base_config, config)
        text = yaml.safe_dump(config)
    layout = profile.config if profile is not None else GENERIC_CONFIG
    run_dir_keys = profile.run.run_dir if profile is not None else ()
    cfg = effective_config(workdir, text, layout)
    if profile is not None and writes_many_folders(profile.run, [cfg]):
        msg = (
            "the config runs several scenarios at once, and a study run is verified "
            "on one run folder: start one run per scenario, each with a run.name "
            "of its own"
        )
        raise UnprocessableError(msg)
    _refuse_taken_folder(knowledge, run_folder(workdir, profile, config))

    if targets is None:
        targets = render_templates(run_targets(profile, None), cfg, run_dir_keys)
    if profile is None:
        verify = [
            VerifyNetwork(stage="solved", path=target)
            for target in targets
            if target.endswith(".nc")
        ]
    else:
        verify = [
            VerifyNetwork(stage=stage, path=path)
            for stage, template in verify_pairs(profile, None)
            for path in render_templates([template], cfg, run_dir_keys)
        ]
    if not any(network.stage == "solved" for network in verify):
        msg = (
            "the run names no solved network to verify, pass a network target "
            "(a .nc path) in targets"
        )
        raise UnprocessableError(msg)
    return text, targets, verify


def _refuse_taken_folder(knowledge: Knowledge | None, folder: str) -> None:
    """Refuse a run that would write over a registered run's folder."""
    verdict = check_reference(
        None,
        runs=knowledge,
        workflow_sha=None,
        in_project=lambda _: True,
        run_dir=folder,
    )
    if verdict.failed:
        raise UnprocessableError(verdict.fail_lines())


__all__ = ["ChangeRun", "prepare_change_run"]
