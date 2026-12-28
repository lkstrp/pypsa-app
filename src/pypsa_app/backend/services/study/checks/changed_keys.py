"""The key check of a study run: the config keys that differ from the reference."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import yaml

from knowledge import GENERIC_CONFIG
from pypsa_app.backend.schemas.study import Verdict
from pypsa_app.backend.services.study.checks.config_static import (
    ConfigMaps,
    check_leaves,
    refuse_unbounded,
)
from pypsa_app.backend.services.study.checks.workflow_code import (
    WorkflowCode,
    refuse_oversized,
)
from pypsa_app.backend.services.study.checks.workflow_edits import WorkflowEdits
from pypsa_app.backend.services.study.gate import (
    load_default_config,
    load_default_schema,
)
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.backend.workflows.config import (
    base_config,
    base_layers,
    changed_leaves,
    deep_merge,
    is_oversized,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.workflows.profile import WorkflowProfile


def check_changed_keys(
    project: Project,
    profile: WorkflowProfile | None,
    reference: Mapping[str, Any],
    study: Mapping[str, Any],
    *,
    workflow_base: str | None = None,
) -> Verdict:
    """Check the keys the study config changes against the reference config.

    Both are merged over the checkout's own config, and the edited checkout is
    what gets read. A key the schema or defaults lack, or an unlisted name in a
    map, passes when a workflow edit reads it anew, see `WorkflowEdits`.
    """
    verdict = Verdict(checker="config-static")
    model_root = project_dir(project)
    layout = profile.config if profile is not None else GENERIC_CONFIG
    default_cfg = load_default_config(
        model_root, layout, profiled=profile is not None, verdict=verdict
    )
    schema = load_default_schema(model_root, layout, verdict)
    try:
        # Ahead of `base_config`, which merges them.
        if any(map(is_oversized, base_layers(model_root, layout))):
            verdict.fail(
                "config-too-large",
                "the checkout's config is too large with its aliases written out",
            )
            return verdict
        base = base_config(model_root, layout)
    except (OSError, ValueError, yaml.YAMLError) as e:
        # The text of `e` can hold a host path or a line of a linked file.
        verdict.fail(
            "config-unparseable",
            f"the checkout's config could not be read as YAML ({type(e).__name__})",
        )
        return verdict
    merged = deep_merge(base, study)
    compared = deep_merge(base, reference)
    leaves = [path for path, _, _ in changed_leaves(merged, compared)]
    if refuse_unbounded(verdict, leaves, default_cfg):
        return verdict
    code = WorkflowCode(model_root)
    if code.oversized:
        refuse_oversized(verdict)
        return verdict
    edits = WorkflowEdits(project, workflow_base, code, verdict)
    maps = ConfigMaps(
        schema,
        default_cfg,
        code.readers if model_root.is_dir() else None,
        edits.newly_reading,
        edits.newly_quoting,
    )
    check_leaves("config", compared, merged, leaves, maps, verdict)
    return verdict
