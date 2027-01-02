"""Dict helpers for workflow configs: merge, dotted get/set, first-present file.

Of the rest of the app it imports only the workdir's containment rule.
"""

from __future__ import annotations

import copy
import errno
import functools
import os
import posixpath
from typing import TYPE_CHECKING, Any

import yaml

from pypsa_app.backend.workdir.tree import is_link_root
from runner.plugin.pypsa_app_snapshot import open_resolved

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence
    from pathlib import Path

    from knowledge import ConfigLayout

# An absent path, distinct from a key that legitimately holds null.
MISSING: object = object()


class _ConfigLoader(yaml.SafeLoader):
    """`SafeLoader` that stays fast on nested merge keys."""

    def flatten_mapping(self, node: yaml.MappingNode) -> None:
        """Inline the merge keys, keeping the last pair of each key as the parsed dict does.

        PyYAML keeps every duplicate, so its list doubles at each nested merge.
        """
        super().flatten_mapping(node)
        pairs: dict[Any, tuple[yaml.Node, yaml.Node]] = {}
        for key, value in node.value:
            scalar = isinstance(key, yaml.ScalarNode)
            pairs[(key.tag, key.value) if scalar else id(key)] = (key, value)
        node.value = list(pairs.values())


def load_yaml(text: str) -> Any:
    """Parse YAML text as `yaml.safe_load` does, also when its merge keys nest."""
    return yaml.load(text, Loader=_ConfigLoader)  # noqa: S506 - a SafeLoader subclass


# Far above a real workflow config, low enough to merge and compare at once.
MAX_CONFIG_NODES = 100_000


def is_oversized(config: Any, limit: int = MAX_CONFIG_NODES) -> bool:
    """Whether a config with every YAML alias written out holds `limit` nodes or more.

    Nested aliases double it at each level, which `deep_merge` and
    `changed_leaves` would walk. Each shared node is counted once here. Every ten
    characters or digits of a scalar count as a node more, as a dump repeats them.
    """
    sizes: dict[int, int] = {}

    def size(node: Any) -> int:
        if isinstance(node, str | bytes):
            return 1 + len(node) // 10
        if isinstance(node, int):
            return 1 + node.bit_length() // 33
        if not isinstance(node, dict | list | tuple):
            return 1
        if id(node) not in sizes:
            # Until it is counted, so that a node holding itself ends at the limit.
            sizes[id(node)] = limit
            children = (*node, *node.values()) if isinstance(node, dict) else node
            sizes[id(node)] = min(limit, 1 + sum(map(size, children)))
        return sizes[id(node)]

    return size(config) >= limit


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

    `deep_merge` takes exponential time on nested YAML aliases. A mapping at the
    path is the top layer's own, not merged with those below it.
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


def read_config_text(root: Path, rel: str) -> str:
    """Return the text of `root/rel`, which a guest may swap at any time.

    `OSError` when it is no regular file, or a link that leads neither below `root`
    nor into the content store.
    """
    path = (root / rel).resolve()
    if not path.is_relative_to(root.resolve()) and not is_link_root(path):
        raise FileNotFoundError(errno.ENOENT, "leads out of the project")
    with os.fdopen(open_resolved(path), encoding="utf-8") as file:
        return file.read()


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
    return tuple(
        _mapping(load_yaml(read_config_text(workdir, rel))) for rel, _, _ in stamps
    )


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
