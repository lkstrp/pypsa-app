"""Resolution of a config's draft or revision against its base."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import yaml
from sqlalchemy import select

from knowledge import GENERIC_CONFIG
from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import Config, ConfigRevision, Project
from pypsa_app.backend.services.configs.fold import apply_layer
from pypsa_app.backend.workdir.git import show_file
from pypsa_app.backend.workflows.profile import profile_for_project

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session


@dataclass(frozen=True)
class Resolution:
    """A config folded over its base."""

    base: dict[Any, Any]
    resolved: dict[Any, Any]
    default_path: str | None
    sha: str | None


def workflow_default(
    project: Project, sha: str | None
) -> tuple[str | None, dict[Any, Any]]:
    """The workflow's default config at `sha` and its path, empty when there is none."""
    if sha is None:
        return None, {}
    profile = profile_for_project(project)
    for candidate in (profile.config if profile else GENERIC_CONFIG).defaults:
        text = show_file(project, sha, candidate)
        if text is None:
            continue
        try:
            parsed = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            msg = "The workflow's default config is not valid YAML"
            raise UnprocessableError(msg) from exc
        if parsed is None:
            parsed = {}
        if not isinstance(parsed, dict):
            msg = "The workflow's default config is not a YAML mapping"
            raise UnprocessableError(msg)
        return candidate, parsed
    return None, {}


def _newest_revision(db: Session, config_id: uuid.UUID) -> ConfigRevision:
    revision = db.scalars(
        select(ConfigRevision)
        .where(ConfigRevision.config_id == config_id)
        .order_by(ConfigRevision.number.desc())
        .limit(1)
    ).first()
    if revision is None:
        msg = "The config this one is based on has no saved version"
        raise UnprocessableError(msg)
    return revision


def _guard_chain(db: Session, config: Config) -> None:
    """Refuse a `based_on` chain that loops back on itself."""
    seen = {config.id}
    node = config
    while node.based_on_config_id is not None:
        if node.based_on_config_id in seen:
            msg = "A config cannot be based on itself"
            raise UnprocessableError(msg)
        seen.add(node.based_on_config_id)
        parent = db.get(Config, node.based_on_config_id)
        if parent is None:
            return
        node = parent


def resolve_draft(db: Session, config: Config) -> Resolution:
    """The draft over the base's newest revision or the default at the project sha."""
    _guard_chain(db, config)
    project = db.get_one(Project, config.project_id)
    if config.based_on_config_id is not None:
        base_rev = _newest_revision(db, config.based_on_config_id)
        base_res = resolve_revision(db, base_rev)
        base, default_path = base_res.resolved, base_res.default_path
    else:
        default_path, base = workflow_default(project, project.workflow_sha)
    return Resolution(
        base, apply_layer(base, config.draft or []), default_path, project.workflow_sha
    )


def _chain(db: Session, revision: ConfigRevision) -> list[ConfigRevision]:
    """The revision and its base revisions, the root last."""
    seen: set[uuid.UUID] = set()
    chain: list[ConfigRevision] = []
    node: ConfigRevision | None = revision
    while node is not None:
        if node.id in seen:
            msg = "A config cannot be based on itself"
            raise UnprocessableError(msg)
        seen.add(node.id)
        chain.append(node)
        node = (
            db.get(ConfigRevision, node.base_revision_id)
            if node.base_revision_id is not None
            else None
        )
    return chain


def revision_overlay(db: Session, revision: ConfigRevision) -> dict[Any, Any]:
    """The revision's layers folded without the workflow default, which Snakemake
    loads itself from the tree being run, with the installed config over it."""
    overlay: dict[Any, Any] = {}
    for layer in reversed(_chain(db, revision)):
        overlay = apply_layer(overlay, layer.change_set)
    return overlay


def draft_overlay(db: Session, config: Config) -> dict[Any, Any]:
    """The draft folded as the worker folds a run's config: over the base config's
    newest revision overlay, without the workflow default."""
    _guard_chain(db, config)
    base: dict[Any, Any] = {}
    if config.based_on_config_id is not None:
        base = revision_overlay(db, _newest_revision(db, config.based_on_config_id))
    return apply_layer(base, config.draft or [])


def resolve_revision(db: Session, revision: ConfigRevision) -> Resolution:
    """The revision over what it pinned: its base revision or the default at its sha."""
    chain = _chain(db, revision)
    root = chain[-1]
    config = db.get_one(Config, root.config_id)
    project = db.get_one(Project, config.project_id)
    default_path, base = workflow_default(project, root.workflow_sha)
    resolved = apply_layer(base, root.change_set)
    for layer in reversed(chain[:-1]):
        base = resolved
        resolved = apply_layer(base, layer.change_set)
    return Resolution(base, resolved, default_path, revision.workflow_sha)
