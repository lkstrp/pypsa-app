"""A bundle run's spec.

The base config with the changes folded on, the targets and the verify networks.

Target and verify entries are `{dotted.key}` templates rendered against the
effective config (workdir files plus overlay). Without a profile the base
lists are empty, so only an invocation's own entries count.
"""

from __future__ import annotations

import itertools
import re
from copy import deepcopy
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import yaml

from boundedyaml import YamlBudgetError
from knowledge import GENERIC_CONFIG
from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.study import VerifyNetwork
from pypsa_app.backend.workflows.config import (
    MISSING,
    base_config,
    deep_get,
    deep_merge,
    deep_set,
    effective_config,
    run_dir_of,
    run_folder_in,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from knowledge import ConfigLayout, VerifyStage
    from pypsa_app.backend.schemas.study import Bundle, Invocation
    from pypsa_app.backend.workflows.profile import WorkflowProfile

_PLACEHOLDER = re.compile(r"\{([A-Za-z0-9_.]+)\}")

MAX_RENDERED_PATHS = 10_000
MAX_RENDERED_CHARS = MAX_RENDERED_PATHS * 1024


def _with_run_dir(
    cfg: Mapping[str, Any], run_dir_keys: Sequence[str]
) -> Mapping[str, Any]:
    """Return `cfg` with the derived `run_dir`, as is without `run_dir_keys`."""
    if not run_dir_keys:
        return cfg
    return {**cfg, "run_dir": run_dir_of(cfg, run_dir_keys)}


def refuse_oversized_paths(
    templates: Sequence[str],
    cfg: Mapping[str, Any],
    run_dir_keys: Sequence[str] = (),
) -> None:
    """Raise `UnprocessableError` when `templates` render too many paths or characters.

    A missing key or an empty list counts as one value, so rendering raises its own
    message for them. The characters are an upper bound, from each key's longest value.
    """
    cfg = _with_run_dir(cfg, run_dir_keys)
    sizes: dict[str, tuple[int, int]] = {}
    total = 0
    chars = 0
    for template in templates:
        parts = _PLACEHOLDER.split(template)
        count = 1
        width = sum(map(len, parts[::2]))
        for key in parts[1::2]:
            if key not in sizes:
                value = deep_get(cfg, key)
                values = value if isinstance(value, list) else [value]
                longest = max((len(str(v)) for v in values), default=0)
                sizes[key] = (len(values) or 1, longest)
            count *= sizes[key][0]
            width += sizes[key][1]
        total += count
        chars += count * width
    if total > MAX_RENDERED_PATHS:
        msg = (
            f"A run holds at most {MAX_RENDERED_PATHS:,} target and verify paths, "
            "and these templates expand to more"
        )
        raise UnprocessableError(msg)
    if chars > MAX_RENDERED_CHARS:
        msg = (
            f"The target and verify paths of a run hold at most {MAX_RENDERED_CHARS:,} "
            "characters, and these templates may expand to more"
        )
        raise UnprocessableError(msg)


def render_templates(
    templates: Sequence[str],
    cfg: Mapping[str, Any],
    run_dir_keys: Sequence[str] = (),
) -> list[str]:
    """Expand `{dotted.key}` placeholders against `cfg`.

    The derived `{run_dir}` (see `run_dir_of`) is included when `run_dir_keys` is
    non-empty.

    A single-element list collapses to its element, a multi-element list fans
    out one rendered path per element, cross-producting when several
    placeholders in one template are lists. Order is template order, then
    list order per placeholder. A config value is literal text, never expanded
    again. A missing key raises `UnprocessableError` naming it, as do templates
    `refuse_oversized_paths` refuses.
    """
    cfg = _with_run_dir(cfg, run_dir_keys)
    refuse_oversized_paths(templates, cfg)
    out: list[str] = []
    for template in templates:
        out.extend(_render_one(template, cfg))
    return out


def _render_one(template: str, cfg: Mapping[str, Any]) -> list[str]:
    # Literal text at the even positions, placeholder keys at the odd ones.
    parts = _PLACEHOLDER.split(template)
    choices = [[part] for part in parts]
    for i in range(1, len(parts), 2):
        key = parts[i]
        value = deep_get(cfg, key)
        if value is MISSING:
            msg = f"target template key '{key}' absent from the effective config"
            raise UnprocessableError(msg)
        values = value if isinstance(value, list) else [value]
        if not values:
            msg = f"target template key '{key}' is an empty list"
            raise UnprocessableError(msg)
        choices[i] = [str(v) for v in values]
    return ["".join(combo) for combo in itertools.product(*choices)]


_VERIFY_STAGE_ORDER: tuple[VerifyStage, ...] = ("prepared", "solved")


def run_targets(
    profile: WorkflowProfile | None, invocation: Invocation | None
) -> list[str]:
    """Return the target templates.

    These are the invocation's when it overrides them, else the profile's own
    (none without a profile) extended by `extra_targets`. Extending is the
    default.
    """
    if invocation is not None and invocation.targets is not None:
        return list(invocation.targets)
    extra = list(invocation.extra_targets) if invocation is not None else []
    base = list(profile.run.targets) if profile is not None else []
    return base + extra


def verify_pairs(
    profile: WorkflowProfile | None, invocation: Invocation | None
) -> list[tuple[VerifyStage, str]]:
    """Return the (stage, template) pairs to verify.

    The profile's verify networks come in `("prepared", "solved")` order by
    default, replaced wholesale by the invocation's `replace_verify_networks`
    when set, then extended by its `verify_networks`. `collected` entries are
    recorded only, never asserted, by the post-run checkers.
    """
    base: list[tuple[VerifyStage, str]]
    if invocation is not None and invocation.replace_verify_networks is not None:
        base = [(vn.stage, vn.path) for vn in invocation.replace_verify_networks]
    else:
        verify = profile.run.verify if profile is not None else {}
        base = [
            (stage, verify[stage]) for stage in _VERIFY_STAGE_ORDER if stage in verify
        ]
    extra = (
        [(vn.stage, vn.path) for vn in invocation.verify_networks]
        if invocation is not None
        else []
    )
    return base + extra


@dataclass(frozen=True)
class RunSpec:
    """Everything a submission needs to dispatch, already rendered."""

    config_text: str
    targets: list[str]
    verify: list[VerifyNetwork]


def fold_config(
    profile: WorkflowProfile | None,
    bundle: Bundle,
    reference_config: Mapping[str, Any] | None = None,
    defaults: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the run's config file content.

    That is the profile's base config, the reference run's config over it, then
    the bundle's changes. `defaults` (the workflow's
    own config) types the keys a change creates: a year segment becomes the int
    key the defaults hold.
    """
    overlay: dict[str, Any] = {}
    if profile is not None:
        overlay = deepcopy(profile.run.base_config)
    if reference_config is not None:
        overlay = deep_merge(overlay, reference_config)
    for change in bundle.changes:
        deep_set(overlay, change.key, change.value, like=defaults)
    return overlay


def checked_config(
    workdir: Path, overlay_text: str, layout: ConfigLayout
) -> dict[str, Any]:
    """Return `effective_config`, refusing a config that cannot be read."""
    subject = "the project's config"
    try:
        # Loaded first, and cached, to tell which of the two is refused.
        base_config(workdir, layout)
        subject = "the run's config"
        return effective_config(workdir, overlay_text, layout)
    except YamlBudgetError as e:
        msg = f"{subject} is too large to load: {e}"
        raise UnprocessableError(msg) from e
    except (yaml.YAMLError, ValueError, OSError) as e:
        # The text of `e` can hold a host path or a line of a linked file.
        msg = f"{subject} could not be read as YAML ({type(e).__name__})"
        raise UnprocessableError(msg) from e


def dump_config(overlay: Mapping[str, Any]) -> str:
    """Return `overlay` as YAML, refusing one nested too deeply to write."""
    try:
        return yaml.safe_dump(dict(overlay))
    except RecursionError as e:
        msg = "the bundle's config is nested too deeply"
        raise UnprocessableError(msg) from e


def run_folder(
    workdir: Path, profile: WorkflowProfile | None, overlay: Mapping[str, Any]
) -> str:
    """Return the folder a run of `overlay` writes under `results/`.

    It has a trailing `/`, empty when the workflow keeps no run folder.
    """
    if profile is None:
        return ""
    cfg = checked_config(workdir, dump_config(overlay), profile.config)
    folder = run_folder_in(cfg, profile.run.run_dir)
    return f"{folder}/" if folder else ""


def build_run_spec(
    workdir: Path,
    profile: WorkflowProfile | None,
    bundle: Bundle,
    reference_config: Mapping[str, Any] | None = None,
) -> RunSpec:
    """Return the bundle's run spec.

    That is the reference config and the changes folded onto the profile's base
    config, targets and verify networks rendered against the effective config.

    Assumes the gate passed. An `UnprocessableError` here means a target or
    verify template names a key that is absent or an empty list, or the templates
    expand past `MAX_RENDERED_PATHS` or `MAX_RENDERED_CHARS`.
    """
    layout = profile.config if profile is not None else GENERIC_CONFIG
    run_dir_keys = profile.run.run_dir if profile is not None else ()
    # The workflow's own config types the keys a change creates: a year becomes
    # the int key the defaults hold, not the string a JSON bundle carries.
    defaults = checked_config(workdir, "", layout) if workdir.is_dir() else {}
    config_text = yaml.safe_dump(
        fold_config(profile, bundle, reference_config, defaults)
    )

    cfg = checked_config(workdir, config_text, layout)
    target_templates = run_targets(profile, bundle.invocation)
    pairs = verify_pairs(profile, bundle.invocation)
    refuse_oversized_paths(
        [*target_templates, *(t for _, t in pairs)], cfg, run_dir_keys
    )
    targets = render_templates(target_templates, cfg, run_dir_keys)
    verify = [
        VerifyNetwork(stage=stage, path=rendered)
        for stage, template in pairs
        for rendered in render_templates([template], cfg, run_dir_keys)
    ]
    return RunSpec(config_text=config_text, targets=targets, verify=verify)


__all__ = [
    "RunSpec",
    "build_run_spec",
    "checked_config",
    "dump_config",
    "effective_config",
    "fold_config",
    "refuse_oversized_paths",
    "render_templates",
    "run_folder",
    "run_targets",
    "verify_pairs",
]
