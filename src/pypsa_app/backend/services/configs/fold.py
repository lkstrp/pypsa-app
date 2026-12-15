"""The pure fold of change sets over a base mapping."""

from __future__ import annotations

import copy
import json
from typing import Any

import yaml

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.run import ConfigDeviation
from pypsa_app.backend.workflows.config import (
    MISSING,
    deep_delete,
    deep_get,
    deep_set,
)

MAX_SEGMENT_CHARS = 200
MAX_VALUE_BYTES = 64 * 1024
OPS = ("set", "unset")

# Distinguishes a key absent from the base from one explicitly set to None.
_ABSENT = object()


def validate_change(path: str, op: str, value: Any = None) -> None:
    """Refuse a malformed change entry."""
    segments = path.split(".")
    if any(not s or len(s) > MAX_SEGMENT_CHARS for s in segments):
        msg = (
            "A config path is dotted, with non-empty segments of at most "
            f"{MAX_SEGMENT_CHARS} characters"
        )
        raise UnprocessableError(msg)
    if op not in OPS:
        msg = "A config change is either set or unset"
        raise UnprocessableError(msg)
    if op == "set":
        try:
            size = len(json.dumps(value, allow_nan=False).encode())
        except (TypeError, ValueError) as exc:
            msg = "A config value must be JSON-serialisable"
            raise UnprocessableError(msg) from exc
        if size > MAX_VALUE_BYTES:
            msg = f"A config value is at most {MAX_VALUE_BYTES // 1024} KB"
            raise UnprocessableError(msg)


def apply_layer(
    base: dict[Any, Any],
    change_set: list[dict[str, Any]],
    like: dict[Any, Any] | None = None,
) -> dict[Any, Any]:
    """`base` with each entry applied in order, leaving `base` untouched.

    `like` types the keys a change writes (see `deep_set`) and defaults to
    `base`: an overlay folded over `{}` passes the workflow default, so `a.2030`
    lands as the int key the default holds.
    """
    template = base if like is None else like
    out = copy.deepcopy(base)
    for entry in change_set:
        path = entry["path"]
        if entry["op"] == "set":
            deep_set(out, path, copy.deepcopy(entry.get("value")), like=template)
            continue
        original = deep_get(base, path)
        if original is MISSING:
            deep_delete(out, path)
        else:
            deep_set(out, path, copy.deepcopy(original), like=template)
    return out


def leaf_diff(resolved: dict[Any, Any], base: dict[Any, Any]) -> list[ConfigDeviation]:
    """Leaves of `resolved` that differ from `base`, as dotted paths."""
    out: list[ConfigDeviation] = []
    _walk(resolved, base, [], out)
    return out


def _walk(
    resolved: dict[Any, Any],
    base: object,
    prefix: list[str],
    out: list[ConfigDeviation],
) -> None:
    base_map = base if isinstance(base, dict) else {}
    for key, value in resolved.items():
        path = [*prefix, str(key)]
        base_value = base_map.get(key, _ABSENT)
        if isinstance(value, dict):
            _walk(value, base_value, path, out)
        elif base_value is _ABSENT:
            out.append(
                ConfigDeviation(path=".".join(path), default=None, current=value)
            )
        elif value != base_value:
            out.append(
                ConfigDeviation(path=".".join(path), default=base_value, current=value)
            )


def render_yaml(mapping: dict[Any, Any]) -> str:
    """The YAML Snakemake reads for a resolved mapping."""
    return yaml.safe_dump(mapping, sort_keys=False)
