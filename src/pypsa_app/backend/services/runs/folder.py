"""The folder a run writes under `results/`, derived from its config snapshot."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import yaml

from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.backend.workflows.config import (
    base_config,
    deep_get,
    deep_merge,
    run_folder_in,
)
from pypsa_app.backend.workflows.profile import profile_for_project

if TYPE_CHECKING:
    from pypsa_app.backend.models import Run

logger = logging.getLogger(__name__)


def run_folder_of(run: Run) -> str | None:
    """Return the run folder of `run`, without a trailing slash.

    It is `None` when no single folder can be derived, for example a scenario
    fan-out that writes several.
    """
    project = run.project
    profile = profile_for_project(project)
    if profile is None or not profile.run.run_dir or run.config_snapshot is None:
        return None
    try:
        overlay = yaml.safe_load(run.config_snapshot)
    except yaml.YAMLError:
        logger.warning("Run %s: config snapshot does not parse", run.id, exc_info=True)
        return None
    if not isinstance(overlay, dict | None):
        return None
    try:
        base = base_config(project_dir(project), profile.config)
    except yaml.YAMLError:
        logger.warning("Run %s: project config does not parse", run.id, exc_info=True)
        return None
    cfg = deep_merge(base, overlay or {})
    for key in profile.run.run_dir:
        if isinstance(deep_get(cfg, key), list | dict):
            return None
    return run_folder_in(cfg, profile.run.run_dir) or None
