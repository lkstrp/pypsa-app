"""Which knobs a config changes against the workflow default, as a semantic diff."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import yaml

from boundedyaml import MAX_YAML_BYTES, YamlBudgetError, load_yaml
from knowledge import GENERIC_CONFIG
from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.schemas.run import ConfigDeviation, ConfigDeviationsResponse
from pypsa_app.backend.services.runs.config_snapshot import read_config_snapshot
from pypsa_app.backend.workdir.git import file_size, show_file
from pypsa_app.backend.workdir.paths import has_git, project_dir
from pypsa_app.backend.workflows.config import (
    MISSING,
    changed_leaves,
    deep_merge,
    first_present,
)
from pypsa_app.backend.workflows.profile import profile_for_project

if TYPE_CHECKING:
    from pypsa_app.backend.models import Project, Run

# One long key above many leaves repeats in every path.
_MAX_PATH_CHARS = 1_000_000


def compute_deviations(default_yaml: str, user_yaml: str) -> list[ConfigDeviation]:
    """Leaves where user-over-default deviates from the stock default."""
    default = _parse_mapping(default_yaml)
    user = _parse_mapping(user_yaml)
    merged = deep_merge(default, user)
    deviations = []
    chars = 0
    for path, before, value in changed_leaves(merged, default):
        parts = [str(part) for part in path]
        chars += sum(map(len, parts)) + len(parts) - 1
        if chars > _MAX_PATH_CHARS:
            msg = "the changed config keys are too long to list"
            raise UnprocessableError(msg)
        deviations.append(
            ConfigDeviation(
                path=".".join(parts),
                default=None if before is MISSING else before,
                current=value,
            )
        )
    return deviations


def _parse_mapping(text: str) -> dict[str, Any]:
    """Parse a YAML mapping, empty text as an empty mapping."""
    try:
        parsed = load_yaml(text)
    except yaml.YAMLError as exc:
        # Only a budget error is free of the file's own lines.
        reason = exc if isinstance(exc, YamlBudgetError) else type(exc).__name__
        msg = f"invalid YAML: {reason}"
        raise UnprocessableError(msg) from exc
    if parsed is None:
        return {}
    if not isinstance(parsed, dict):
        msg = "config must be a YAML mapping"
        raise UnprocessableError(msg)
    return parsed


def _read_default(project: Project, sha: str, path: str) -> str | None:
    """Return the default config at a commit, None when absent."""
    # Ahead of reading it, as git hands over the whole file at once.
    if (file_size(project, sha, path) or 0) > MAX_YAML_BYTES:
        msg = f"invalid YAML: the YAML is too large: more than {MAX_YAML_BYTES} bytes"
        raise UnprocessableError(msg)
    return show_file(project, sha, path)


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
        _read_default(project, sha, default_path) if default_path is not None else None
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
