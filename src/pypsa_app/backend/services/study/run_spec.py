"""A bundle run's spec.

The base config with the changes folded on, the targets and the verify networks.

Target and verify entries are `{dotted.key}` templates rendered against the
effective config (workdir files plus overlay). Without a profile the base
lists are empty, so only an invocation's own entries count.
"""

from __future__ import annotations

import posixpath
import re
from copy import deepcopy
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import yaml

from knowledge import GENERIC_CONFIG
from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.study import VerifyNetwork
from pypsa_app.backend.workflows.config import (
    MISSING,
    deep_get,
    deep_merge,
    deep_set,
    first_present,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from knowledge import ConfigLayout, VerifyStage
    from pypsa_app.backend.schemas.study import Bundle, Invocation
    from pypsa_app.backend.workflows.profile import WorkflowProfile

_PLACEHOLDER = re.compile(r"\{([A-Za-z0-9_.]+)\}")


def effective_config(
    workdir: Path, overlay_text: str, layout: ConfigLayout
) -> dict[str, Any]:
    """Return the config a workflow run in `workdir` will actually see.

    It is layered the way snakemake layers it: the first present default, then
    the first present installed config, then the overlay.
    """
    cfg: dict[str, Any] = {}
    for rel in (
        first_present(workdir, layout.defaults),
        first_present(workdir, layout.installed),
    ):
        if rel is not None:
            cfg = deep_merge(cfg, _mapping(yaml.safe_load((workdir / rel).read_text())))
    return deep_merge(cfg, yaml.safe_load(overlay_text) or {})


def _mapping(doc: Any) -> dict[str, Any]:
    """`doc` when a mapping, else empty (the gate warns `config-default-shape`)."""
    return doc if isinstance(doc, dict) else {}


def _run_dir(cfg: Mapping[str, Any], keys: Sequence[str]) -> str:
    """Each non-empty value at `keys`, joined with a trailing `/`."""
    parts = (deep_get(cfg, key) for key in keys)
    return "".join(f"{part}/" for part in parts if part not in (MISSING, None, ""))


def render_templates(
    templates: Sequence[str],
    cfg: Mapping[str, Any],
    run_dir_keys: Sequence[str] = (),
) -> list[str]:
    """Expand `{dotted.key}` placeholders against `cfg`.

    The derived `{run_dir}` (see `_run_dir`) is included when `run_dir_keys` is
    non-empty.

    A single-element list collapses to its element, a multi-element list fans
    out one rendered path per element, cross-producting when several
    placeholders in one template are lists. Order is template order, then
    list order per placeholder. A missing key raises `UnprocessableError` naming it.
    """
    if run_dir_keys:
        cfg = {**cfg, "run_dir": _run_dir(cfg, run_dir_keys)}
    out: list[str] = []
    for template in templates:
        out.extend(_render_one(template, cfg))
    return out


def _render_one(template: str, cfg: Mapping[str, Any]) -> list[str]:
    match = _PLACEHOLDER.search(template)
    if not match:
        return [template]
    key = match.group(1)
    value = deep_get(cfg, key)
    if value is MISSING:
        msg = f"target template key '{key}' absent from the effective config"
        raise UnprocessableError(msg)
    values = value if isinstance(value, list) else [value]
    if not values:
        msg = f"target template key '{key}' is an empty list"
        raise UnprocessableError(msg)
    rendered: list[str] = []
    for v in values:
        piece = template[: match.start()] + str(v) + template[match.end() :]
        rendered.extend(_render_one(piece, cfg))
    return rendered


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


def run_folder(
    workdir: Path, profile: WorkflowProfile | None, overlay: Mapping[str, Any]
) -> str:
    """Return the folder a run of `overlay` writes under `results/`.

    It has a trailing `/`, empty when the workflow keeps no run folder.
    """
    if profile is None:
        return ""
    cfg = effective_config(workdir, yaml.safe_dump(dict(overlay)), profile.config)
    folder = _run_dir(cfg, profile.run.run_dir)
    # `./a` and `b/../a` name the same folder as `a`.
    return f"{posixpath.normpath(folder)}/" if folder else ""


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
    verify template names a key absent from the effective config.
    """
    layout = profile.config if profile is not None else GENERIC_CONFIG
    run_dir_keys = profile.run.run_dir if profile is not None else ()
    # The workflow's own config types the keys a change creates: a year becomes
    # the int key the defaults hold, not the string a JSON bundle carries.
    defaults = effective_config(workdir, "", layout) if workdir.is_dir() else {}
    config_text = yaml.safe_dump(
        fold_config(profile, bundle, reference_config, defaults)
    )

    cfg = effective_config(workdir, config_text, layout)
    targets = render_templates(
        run_targets(profile, bundle.invocation), cfg, run_dir_keys
    )
    verify = [
        VerifyNetwork(stage=stage, path=rendered)
        for stage, template in verify_pairs(profile, bundle.invocation)
        for rendered in render_templates([template], cfg, run_dir_keys)
    ]
    return RunSpec(config_text=config_text, targets=targets, verify=verify)


__all__ = [
    "RunSpec",
    "build_run_spec",
    "effective_config",
    "fold_config",
    "render_templates",
    "run_folder",
    "run_targets",
    "verify_pairs",
]
