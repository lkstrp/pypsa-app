"""Dict helpers for workflow configs: merge, dotted get/set, first-present file.

A leaf module: no imports from the rest of the app.
"""

from __future__ import annotations

import copy
import functools
import posixpath
from typing import TYPE_CHECKING, Any

from boundedyaml import load_yaml, read_bounded

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence
    from pathlib import Path

    from knowledge import ConfigLayout

# An absent path, distinct from a key that legitimately holds null.
MISSING: object = object()


def deep_merge(base: Mapping[str, Any], overlay: Mapping[str, Any]) -> dict[str, Any]:
    """Merge `overlay` over `base` the way snakemake's `update_config` does.

    Dicts merge recursively, anything else is replaced by the overlay value. The
    result shares nothing with either input.
    """
    return copy.deepcopy(_merged(base, overlay))


def _merged(base: Mapping[str, Any], overlay: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merged(out[key], value)
        else:
            out[key] = value
    return out


def changed_leaves(
    merged: Mapping[Any, Any], base: object, prefix: tuple[Any, ...] = ()
) -> Iterator[tuple[tuple[Any, ...], Any, Any]]:
    """Yield the path, base value and value of each leaf of `merged` that differs.

    Keys stay as parsed, since YAML allows non-string ones. The base value is
    `MISSING` for a key `base` lacks.
    """
    base_map = base if isinstance(base, dict) else {}
    for key, value in merged.items():
        path = (*prefix, key)
        base_value = base_map.get(key, MISSING)
        # An empty block has no leaves, so it counts itself unless it replaces a block
        if isinstance(value, dict) and (value or isinstance(base_value, dict)):
            yield from changed_leaves(value, base_value, path)
        elif (
            base_value is MISSING
            or value != base_value
            # Python holds True == 1, YAML and the type check do not.
            or isinstance(value, bool) != isinstance(base_value, bool)
        ):
            yield path, base_value, value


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


def layered_get(layers: Sequence[Mapping[str, Any]], dotted: str) -> Any:
    """Return `deep_get` of the merged `layers`, lowest first, without merging them.

    A mapping at the path is the top layer's own, not merged with those below it.
    """
    nodes: list[Any] = list(layers)
    for part in dotted.split("."):
        found: list[Any] = []
        for node in nodes:
            if not isinstance(node, dict):
                continue
            key = _dict_key(node, part)
            if key not in node:
                continue
            # Only a mapping over a mapping keeps what lies below it.
            if not (found and isinstance(found[-1], dict) and isinstance(node[key], dict)):
                found.clear()
            found.append(node[key])
        if not found:
            return MISSING
        nodes = found
    return nodes[-1]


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


def base_config(workdir: Path, layout: ConfigLayout) -> dict[str, Any]:
    """Return the config a workflow run in `workdir` sees before its overlay.

    Layered as snakemake does: first present default, then first present installed config.
    Cached until a file's mtime or size changes, so the result is shared: read it only.
    """
    return _layered(workdir, _stamps(workdir, layout))


def base_layers(workdir: Path, layout: ConfigLayout) -> tuple[dict[str, Any], ...]:
    """Return the configs `base_config` merges, lowest first, cached and shared like it."""
    return _loaded(workdir, _stamps(workdir, layout))


def _stamps(workdir: Path, layout: ConfigLayout) -> tuple[tuple[str, int, int], ...]:
    stamps = []
    for rel in (
        first_present(workdir, layout.defaults),
        first_present(workdir, layout.installed),
    ):
        if rel is not None:
            stat = (workdir / rel).stat()
            stamps.append((rel, stat.st_mtime_ns, stat.st_size))
    return tuple(stamps)


@functools.lru_cache(maxsize=64)
def _loaded(
    workdir: Path, stamps: tuple[tuple[str, int, int], ...]
) -> tuple[dict[str, Any], ...]:
    return tuple(_mapping(load_config_file(workdir / rel)) for rel, _, _ in stamps)


def load_config_file(path: Path) -> Any:
    """Parse the YAML file at `path`, within the limits of `boundedyaml`."""
    with path.open("rb") as handle:
        return load_yaml(read_bounded(handle))


@functools.lru_cache(maxsize=64)
def _layered(
    workdir: Path, stamps: tuple[tuple[str, int, int], ...]
) -> dict[str, Any]:
    cfg: dict[str, Any] = {}
    for layer in _loaded(workdir, stamps):
        cfg = deep_merge(cfg, layer)
    return cfg


def effective_config(
    workdir: Path, overlay_text: str, layout: ConfigLayout
) -> dict[str, Any]:
    """Return the config a workflow run in `workdir` will actually see: `base_config`, then the overlay."""
    return deep_merge(base_config(workdir, layout), load_yaml(overlay_text) or {})


def _mapping(doc: Any) -> dict[str, Any]:
    """`doc` when a mapping, else empty (the gate warns `config-default-shape`)."""
    return doc if isinstance(doc, dict) else {}


def run_dir_of(cfg: Mapping[str, Any], keys: Sequence[str]) -> str:
    """Each non-empty value at `keys`, joined with a trailing `/`."""
    parts = (deep_get(cfg, key) for key in keys)
    return "".join(f"{part}/" for part in parts if part not in (MISSING, None, ""))


def run_folder_in(cfg: Mapping[str, Any], keys: Sequence[str]) -> str:
    """The folder `run_dir_of` names, normalised and without a trailing `/`.

    Empty when the config names no folder.
    """
    folder = run_dir_of(cfg, keys)
    # `./a` and `b/../a` name the same folder as `a`.
    return posixpath.normpath(folder) if folder.strip("/.") else ""
