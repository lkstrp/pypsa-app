"""Which knobs a config changes against the workflow default, as a semantic diff."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import yaml

from knowledge import GENERIC_CONFIG
from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.schemas.run import ConfigDeviation, ConfigDeviationsResponse
from pypsa_app.backend.services.runs.config_snapshot import read_config_snapshot
from pypsa_app.backend.workdir.git import show_file
from pypsa_app.backend.workdir.paths import has_git, project_dir
from pypsa_app.backend.workflows.config import (
    MISSING,
    changed_leaves,
    deep_merge,
    first_present,
)
from pypsa_app.backend.workflows.profile import profile_for_project

if TYPE_CHECKING:
    from pypsa_app.backend.models import Run


def compute_deviations(default_yaml: str, user_yaml: str) -> list[ConfigDeviation]:
    """Leaves where user-over-default deviates from the stock default."""
    default = _parse_mapping(default_yaml)
    user = _parse_mapping(user_yaml)
    merged = deep_merge(default, user)
    return [
        ConfigDeviation(
            path=".".join(map(str, path)),
            default=None if before is MISSING else before,
            current=value,
        )
        for path, before, value in changed_leaves(merged, default)
    ]


def _parse_mapping(text: str) -> dict[str, Any]:
    """Parse a YAML mapping, empty text as an empty mapping."""
    try:
        parsed = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        msg = f"invalid YAML: {exc}"
        raise UnprocessableError(msg) from exc
    if parsed is None:
        return {}
    if not isinstance(parsed, dict):
        msg = "config must be a YAML mapping"
        raise UnprocessableError(msg)
    return parsed


def run_config_deviations(run: Run) -> ConfigDeviationsResponse:
    """How the run's frozen config deviates from the stock default.

    That is the default at the project's pinned commit, or in a registered folder,
    which has none, at the user's HEAD when the run was dispatched. The run's own
    commit already holds their uncommitted edits.
    """
    snapshot = read_config_snapshot(run)
    project = run.project
    sha = project.workflow_sha if project.path is None else run.user_head_sha
    if sha is None or not has_git(project):
        msg = "Project has no workflow"
        raise NotFoundError(msg)
    profile = profile_for_project(project)
    candidates = (profile.config if profile else GENERIC_CONFIG).defaults
    default_path = first_present(project_dir(project), candidates)
    default_yaml = (
        show_file(project, sha, default_path) if default_path is not None else None
    )
    if default_path is None or default_yaml is None:
        msg = "Default config is absent from the checkout or at its base commit"
        raise NotFoundError(msg)
    return ConfigDeviationsResponse(
        base_sha=sha,
        configfile=run.configfile or "",
        default_config_path=default_path,
        deviations=compute_deviations(default_yaml, snapshot),
    )
