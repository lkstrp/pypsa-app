"""The folder a run writes under `results/`, derived from its config snapshot."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import yaml

from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.backend.workflows.config import (
    MISSING,
    base_layers,
    deep_set,
    layered_get,
    load_yaml,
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
    # PyYAML raises a plain ValueError for an impossible date such as 2013-02-30.
    # Deep nesting ends in a RecursionError.
    try:
        overlay = load_yaml(run.config_snapshot)
    except (yaml.YAMLError, ValueError, RecursionError):
        logger.warning("Run %s: config snapshot does not parse", run.id, exc_info=True)
        return None
    if not isinstance(overlay, dict | None):
        return None
    try:
        base = base_layers(project_dir(project), profile.config)
    except (yaml.YAMLError, ValueError, RecursionError, OSError):
        logger.warning("Run %s: project config does not parse", run.id, exc_info=True)
        return None
    layers = [*base, overlay or {}]
    fan_out = profile.run.fan_out
    fans_out = fan_out and all(layered_get(layers, k) == v for k, v in fan_out.items())
    values = {key: layered_get(layers, key) for key in profile.run.run_dir}
    if fans_out or any(isinstance(v, list | dict) for v in values.values()):
        return None
    cfg: dict[str, Any] = {}
    for key, value in values.items():
        if value is not MISSING:
            deep_set(cfg, key, value)
    return run_folder_in(cfg, profile.run.run_dir) or None
