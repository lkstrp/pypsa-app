"""The config-static check.

Does a bundle's config surface exist, type-check, and get read by the model?

Pure over what the caller loaded: the workflow's config schema, its default
config and a consumer index. Each change's dotted key must exist, the new value's
type must match the default's, and the key's name must have a live consumer
(grepped, never invented, so a dead key cannot let the run quietly ignore the
change). `grep_consumers` is the pure
file scan the caller builds the index from.
"""

import re
from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from pypsa_app.backend.schemas.study import ConfigChange, Verdict
from pypsa_app.backend.workflows.config import MISSING, deep_get

# A token or pattern to the model-relative files reading it.
ConsumerIndex = Callable[[str | re.Pattern[str]], list[str]]

_GREP_CAP = 25

_JSON_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "array": (list,),
    "object": (dict,),
    "null": (type(None),),
}
# Stands for an `additionalProperties: true` block, which admits every key below it.
_OPEN: dict[str, Any] = {"additionalProperties": True}
# Admitted through an open block by the default config alone: no schema type.
_GATED: dict[str, Any] = {"additionalProperties": True}


def type_compatible(default: Any, value: Any) -> bool:
    """Is `value` a legal replacement for a default of this shape?

    Bool is its own type (never numeric-compatible), plain numbers cross
    int/float, and a list value against a scalar default is checked
    element-wise.
    """
    if default is None or value is None:
        return True
    if isinstance(default, bool) or isinstance(value, bool):
        return isinstance(default, bool) and isinstance(value, bool)
    if isinstance(default, int | float) and isinstance(value, int | float):
        return True
    if isinstance(value, list) and not isinstance(default, list) and value:
        return all(type_compatible(default, el) for el in value)
    return type(default) is type(value)


def _resolve_ref(schema: dict[str, Any], node: Any) -> dict[str, Any] | None:
    """Return the node with its local `$ref` chain followed.

    The result is None when it is not a schema object or the ref does not
    resolve.
    """
    for _ in range(32):
        if not isinstance(node, dict):
            return None
        ref = node.get("$ref")
        if not isinstance(ref, str):
            return node
        target: Any = schema
        for part in ref.removeprefix("#/").split("/"):
            if not isinstance(target, dict) or part not in target:
                return None
            target = target[part]
        node = target
    return None


def _branches(schema: dict[str, Any], node: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the node plus its anyOf/oneOf alternatives.

    Refs are resolved and nested alternatives flattened.
    """
    out = [node]
    for alt in node.get("anyOf") or node.get("oneOf") or []:
        resolved = _resolve_ref(schema, alt)
        if resolved is not None:
            out.extend(_branches(schema, resolved))
    return out


def _child_node(
    schema: dict[str, Any],
    branch: dict[str, Any],
    part: str,
    dotted: str,
    default_cfg: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Return the node one segment of the dotted key lands on under one branch."""
    props = branch.get("properties")
    extra = branch.get("additionalProperties")
    if isinstance(props, dict) and part in props:
        return _resolve_ref(schema, props[part])
    if isinstance(extra, dict):
        return _resolve_ref(schema, extra)
    if extra is not True:
        return None
    if props and default_cfg is not None:
        return _GATED if deep_get(default_cfg, dotted) is not MISSING else None
    return _OPEN


def schema_nodes(
    schema: dict[str, Any],
    dotted: str,
    default_cfg: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Return the schema nodes a dotted key lands on, empty when not admitted.

    An `additionalProperties: true` block that also names properties admits
    only a key whose full dotted path is in the default config, and returns
    `_GATED`: the schema says nothing about its value, so the caller falls
    back to the default's type.
    """
    frontier: list[dict[str, Any]] = [schema]
    for part in dotted.split("."):
        nxt: list[dict[str, Any]] = []
        for node in frontier:
            if node is _GATED:
                nxt.append(_GATED)
                continue
            for branch in _branches(schema, node):
                child = _child_node(schema, branch, part, dotted, default_cfg)
                if child is not None:
                    nxt.append(child)
        if not nxt:
            return []
        frontier = nxt
    return frontier


def declares_key(schema: dict[str, Any], dotted: str) -> bool:
    """Whether the schema itself describes a dotted key, not just an open block."""
    return any(node is not _OPEN for node in schema_nodes(schema, dotted))


def _branch_allows(branch: dict[str, Any], value: Any) -> bool:
    """Whether one resolved anyOf/oneOf branch accepts `value`."""
    if "const" in branch:
        return bool(branch["const"] == value)
    if "enum" in branch:
        return value in branch["enum"]
    types = branch.get("type")
    for name in types if isinstance(types, list) else [types]:
        accepted = _JSON_TYPES.get(str(name), ())
        if isinstance(value, bool):
            if bool in accepted:
                return True
        elif accepted and isinstance(value, accepted) and bool not in accepted:
            return True
    return False


def _schema_allows(
    schema: dict[str, Any], nodes: list[dict[str, Any]], value: Any
) -> bool:
    """Whether some anyOf/oneOf branch of the nodes accepts `value`.

    A branch's `const` or `enum` decides before its `type`.
    """
    for node in nodes:
        if node is _OPEN:
            return True
        if node is _GATED:
            continue
        for alt in node.get("anyOf") or node.get("oneOf") or []:
            branch = _resolve_ref(schema, alt)
            if branch is not None and _branch_allows(branch, value):
                return True
    return False


def token_pattern(token: str) -> re.Pattern[str]:
    """Match `token` as a whole word, also one ending in a symbol (`heat500+`)."""
    return re.compile(r"(?<!\w)" + re.escape(token) + r"(?!\w)")


def consumer_name(key: str) -> str:
    """Return the name a script reads a dotted key by.

    A year (`co2.2030`) is looked up by the script, so the name above it counts.
    """
    parts = key.split(".")
    return next((p for p in reversed(parts) if not p.lstrip("-").isdigit()), parts[-1])


def _map_block(
    schema: dict[str, Any], key: str, default_cfg: dict[str, Any] | None
) -> str | None:
    """Return the dotted path of the named key above the map entry `key` addresses.

    An entry the schema admits without naming it can be data, such as a row of the
    cost table, which a script applies without spelling it out. None when only the
    default config admits the key.
    """
    nodes = schema_nodes(schema, key, default_cfg)
    if not nodes or any(node is _GATED for node in nodes):
        return None
    parts = key.split(".")
    parents = [schema]
    block = None
    for i, part in enumerate(parts, start=1):
        for parent in parents:
            for branch in _branches(schema, parent):
                if part in (branch.get("properties") or {}):
                    block = ".".join(parts[:i])
        parents = schema_nodes(schema, ".".join(parts[:i]), default_cfg)
    return block


def _holds_options(
    block: str, key: str, default_cfg: dict[str, Any] | None, consumers: ConsumerIndex
) -> bool:
    """Whether scripts read the entries next to `key` by name, so it needs a reader too.

    Looks at the innermost block the default config holds, from the parent of `key`
    up to `block`. Its entries are options when one is read directly beneath the
    block's name, or when it has several and each is looked up by name: a rule can
    hand the block to a script under another name. A single such entry proves little,
    since it can be the one row of a map.
    """
    if block == key:
        return False
    path = key.rpartition(".")[0]
    while not isinstance(entries := deep_get(default_cfg, path), dict):
        if path == block:
            return False
        path = path.rpartition(".")[0]
    if not entries:
        return False
    name = re.escape(path.rpartition(".")[2])
    names = [re.escape(str(entry)) for entry in entries]
    either = "|".join(names)
    beneath = (
        rf"(?<!\w){name}(?:['\"]?\s*+\]?+\s*+(?:\[|,|\.get\()\s*+['\"](?:{either})['\"]"
        rf"|\.(?:{either})(?!\w))"
    )
    if consumers(re.compile(beneath)):
        return True
    return len(names) > 1 and all(
        consumers(re.compile(rf"(?:\[|\.get\()\s*+['\"]{entry}['\"]"))
        for entry in names
    )


def is_workflow_code(path: str) -> bool:
    """Whether a model-relative path is workflow code, which may read a config key."""
    file = PurePosixPath(path)
    return path == "Snakefile" or (
        file.parts[0] in ("scripts", "rules")
        and (file.suffix in (".py", ".smk") or file.name == "Snakefile")
    )


def grep_consumers(
    model_root: Path, token: str | re.Pattern[str], cap: int = _GREP_CAP
) -> list[str]:
    """Model-relative paths of files that read `token` (word-boundary) or match it."""
    pattern = token_pattern(token) if isinstance(token, str) else token
    files: list[Path] = []
    snakefile = model_root / "Snakefile"
    if snakefile.is_file():
        files.append(snakefile)
    for sub in ("scripts", "rules"):
        files.extend(
            p
            for p in (model_root / sub).rglob("*")
            if p.is_file() and is_workflow_code(p.relative_to(model_root).as_posix())
        )

    hits: list[str] = []
    for f in files:
        try:
            text = f.read_text(errors="ignore")
        except OSError:
            continue
        if pattern.search(text):
            hits.append(str(f.relative_to(model_root)))
            if len(hits) >= cap:
                break
    return hits


def _check_declared(
    addr: str,
    key: str,
    value: Any,
    default_cfg: dict[str, Any] | None,
    schema: dict[str, Any] | None,
    verdict: Verdict,
) -> None:
    """Check that the key exists and its value fits.

    The schema decides existence, except that under named properties beside
    `additionalProperties: true` the default config decides too. Without a
    schema the default config decides. A key the default lacks gets no type check.
    """
    default = MISSING if default_cfg is None else deep_get(default_cfg, key)
    nodes: list[dict[str, Any]] = []
    if schema is not None:
        nodes = schema_nodes(schema, key, default_cfg)
        if not nodes:
            verdict.fail(
                "key-not-in-schema",
                f"{addr}: '{key}' is not in the model's config schema -- "
                "never introduce a new key",
            )
            return
        verdict.ok("key-exists", f"{addr}: '{key}' found in the config schema")
    elif default_cfg is not None:
        if default is MISSING:
            verdict.fail(
                "key-not-in-schema",
                f"{addr}: '{key}' does not exist in the model's default "
                "config -- never introduce a new key",
            )
            return
        verdict.ok("key-exists", f"{addr}: '{key}' found (default: {default!r})")

    if default is MISSING:
        return
    if not type_compatible(default, value) and not (
        schema is not None and _schema_allows(schema, nodes, value)
    ):
        verdict.fail(
            "type-mismatch",
            f"{addr}: '{key}' default is {type(default).__name__} but "
            f"new value {value!r} is {type(value).__name__}",
        )


def check_config_static(
    changes: Sequence[ConfigChange],
    *,
    schema: dict[str, Any] | None,
    default_cfg: dict[str, Any] | None,
    consumers: ConsumerIndex | None,
) -> Verdict:
    """Validate the changes' config surface.

    Pure: changes and what the caller loaded in, verdict out. `consumers=None`
    means no model checkout.
    """
    verdict = Verdict(checker="config-static")
    for index, change in enumerate(changes):
        addr = f"changes/{index}"
        check_key(
            addr,
            change.key,
            change.value,
            default_cfg=default_cfg,
            schema=schema,
            consumers=consumers,
            verdict=verdict,
        )
    return verdict


def check_key(
    addr: str,
    key: str,
    value: Any,
    *,
    default_cfg: dict[str, Any] | None,
    schema: dict[str, Any] | None,
    consumers: ConsumerIndex | None,
    verdict: Verdict,
) -> None:
    """Check that one dotted key exists, takes the value and is read."""
    _check_declared(addr, key, value, default_cfg, schema, verdict)
    if consumers is None:
        verdict.warn(
            "no-model-checkout",
            f"{addr}: model checkout absent -- consumer check skipped",
        )
        return
    name = consumer_name(key)
    hits = consumers(name)
    if (
        not hits
        and schema is not None
        and (block := _map_block(schema, key, default_cfg))
        and not _holds_options(block, key, default_cfg, consumers)
    ):
        name = block.rpartition(".")[2]
        hits = consumers(name)
    if not hits:
        verdict.fail(
            "dead-key",
            f"{addr}: no script/rule reads '{name}' -- the run would "
            "succeed while silently ignoring this change",
        )
    else:
        verdict.ok(
            "live-consumer",
            f"{addr}: '{name}' read by {len(hits)} file(s), e.g. {hits[0]}",
        )
