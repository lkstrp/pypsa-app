"""Dict helpers for workflow configs: merge, dotted get/set, first-present file.

A leaf module: standard library only.
"""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

# An absent path, distinct from a key that legitimately holds null.
MISSING: object = object()


def deep_merge(base: Mapping[str, Any], overlay: Mapping[str, Any]) -> dict[str, Any]:
    """Merge `overlay` over `base` the way snakemake's `update_config` does.

    Dicts merge recursively, anything else is replaced by a deep copy of the
    overlay value.
    """
    out = copy.deepcopy(dict(base))
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def _dict_key(node: dict[Any, Any], part: str) -> Any:
    """Resolve a path segment to the int key YAML parsed, when the node holds one."""
    if part in node:
        return part
    if part.lstrip("-").isdigit() and int(part) in node:
        return int(part)
    return part


def deep_get(cfg: Any, dotted: str) -> Any:
    """Walk a dotted path, `MISSING` for an absent key or a non-dict intermediate."""
    node = cfg
    for part in dotted.split("."):
        if not isinstance(node, dict):
            return MISSING
        key = _dict_key(node, part)
        if key not in node:
            return MISSING
        node = node[key]
    return node


def _set_key(node: dict[Any, Any], like: Any, part: str) -> Any:
    """The key a segment is written under: the int YAML parsed when the node or
    its template `like` holds int keys at that level, else the string."""
    if part in node or not part.lstrip("-").isdigit():
        return part
    number = int(part)
    for source in (node, like):
        if isinstance(source, dict) and (
            number in source or any(isinstance(k, int) for k in source)
        ):
            return number
    return part


def _typed_keys(value: Any, like: Any) -> Any:
    """`value` with every mapping's keys typed as `_set_key` types a segment,
    level by level against `like`; lists and scalars pass through."""
    if not isinstance(value, dict):
        return value
    out: dict[Any, Any] = {}
    for part, child in value.items():
        key = _set_key({}, like, part) if isinstance(part, str) else part
        out[key] = _typed_keys(child, like.get(key) if isinstance(like, dict) else None)
    return out


def deep_set(
    mapping: dict[Any, Any],
    dotted: str,
    value: Any,
    like: Mapping[Any, Any] | None = None,
) -> None:
    """Set a dotted path, creating nested dicts and replacing non-dict intermediates.

    `like` is a config of the same shape (the workflow's defaults, say): a digit
    segment becomes an int key where it holds int keys at that level, as YAML
    would have parsed it, so `a.2030` lands beside the defaults' `2030`. A
    mapping value's keys are typed the same way: a bundle stored as JSON gives
    `{"2030": 0.2}`, which lands as `{2030: 0.2}`.
    """
    parts = dotted.split(".")
    node = mapping
    template: Any = like
    for part in parts[:-1]:
        key = _set_key(node, template, part)
        child = node.get(key)
        if not isinstance(child, dict):
            child = {}
            node[key] = child
        node = child
        template = template.get(key) if isinstance(template, dict) else None
    key = _set_key(node, template, parts[-1])
    node[key] = _typed_keys(
        value, template.get(key) if isinstance(template, dict) else None
    )


def first_present(root: Path, candidates: Sequence[str]) -> str | None:
    """The first candidate (relative string) that is a file under `root`."""
    return next((c for c in candidates if (root / c).is_file()), None)


def deep_delete(mapping: dict[Any, Any], dotted: str) -> None:
    """Remove the leaf at a dotted path, a no-op when any step is absent."""
    *parents, last = dotted.split(".")
    node: Any = mapping
    for part in parents:
        if not isinstance(node, dict):
            return
        key = _dict_key(node, part)
        if key not in node:
            return
        node = node[key]
    if isinstance(node, dict):
        node.pop(_dict_key(node, last), None)
