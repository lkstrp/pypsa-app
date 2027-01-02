"""The config-static check.

Does a bundle's config surface exist, type-check, and get read by the model?

Pure over what the caller loaded: the workflow's config schema, its default
config and a consumer index. Each change's dotted key must exist, the new value's
type must match the default's, and the key's name must have a live consumer
(grepped, never invented, so a dead key cannot let the run quietly ignore the
change). The caller builds the index from a `WorkflowCode`.
"""

import contextlib
import re
import reprlib
from bisect import bisect_left
from collections.abc import (
    Callable,
    Generator,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from difflib import get_close_matches
from functools import cache
from itertools import islice
from typing import Any

from pypsa_app.backend.schemas.study import ConfigChange, Verdict
from pypsa_app.backend.services.study.checks.workflow_code import (
    QUOTED,
    STRING,
    EntriesRead,
    PassedOn,
    Read,
    Search,
)
from pypsa_app.backend.workflows.config import (
    MISSING,
    changed_leaves,
    deep_get,
    deep_set,
)

# A token or read to the model-relative files holding it.
ConsumerIndex = Callable[[Search], list[str]]
# A key and its names nothing declares, to an edited file that newly reads it.
EditIndex = Callable[[str, list[str]], str | None]
# A key holding a dot to an edited file that newly quotes it.
QuoteIndex = Callable[[str], str | None]

# Each changed key costs a search of the workflow code.
MAX_CHANGED_KEYS = 2000
# Characters of a dotted key. A check walks each key segment by segment.
MAX_KEY_LENGTH = 500
# Known names a refusal lists.
_MAX_LISTED = 10
# Matching costs grow with the typed name, which the request controls.
_MAX_MATCHED = 64
# A recursive schema doubles a hint's nested paths with each dot.
_MAX_PATHS = 1000
# Characters of known names one check compares for its hints, about a second's work.
_MAX_COMPARED = 500_000
# Levels of alternatives nested in alternatives, which `_branches` recurses into.
_MAX_ALTERNATIVE_DEPTH = 50
# Every walk splits and follows a `$ref` again at each place that holds it.
_MAX_REF_LENGTH = 200
_MAX_REF_HOPS = 8
# Schema nodes, `$ref` segments, listed names and compared values one check visits.
# Changing all 1,100 defaults of a large workflow takes under 20,000.
_MAX_SCHEMA_STEPS = 500_000
_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")

# Each runs once over the workflow code and captures every name read that way. That
# code is written in the project's VM and `re` holds the GIL, so each must take
# linear time.
_LOOKED_UP = re.compile(r"(?:\[|\.get\()\s*+" + STRING + ")")
# Read as a whole, not subscripted.
_WHOLE = re.compile(STRING + r"(?!\s*+\]\s*+\[))|\.(\w++)(?!\s*+\[)")
_BY_VARIABLE = re.compile(r"\[\s*+" + STRING + r"\s*+\]\s*+\[\s*+[^\W\d])")
# A map and the literal read directly beneath it.
_ENTRY = r"""\s*+\]?+\s*+(?:\[|,|\.get\()\s*+['"]([^'"\n]*+)['"]"""
# A name and the literal read directly beneath it. A pair in brackets is the index
# of a table (`costs.at["gas", "lifetime"]`).
_BENEATH = re.compile(
    rf"""['"](?=([^'"\n]*+)['"]{_ENTRY})(?!(?<=\[['"])[^'"\n]*+['"]\s*+,)"""
    rf"""|(?<![\w'"])(?=(\w++){_ENTRY})"""
    r"""|(?<!\w)(?=(\w++)\.(\w++))"""
)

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


class _SchemaBudgetError(Exception):
    """A check visited more of the schema than `_MAX_SCHEMA_STEPS`."""


class _MeteredSchema(dict[str, Any]):
    """A schema that counts the steps taken through it, over all its walks."""

    steps = 0

    def spend(self, steps: int) -> None:
        self.steps += steps
        if self.steps > _MAX_SCHEMA_STEPS:
            raise _SchemaBudgetError


def _spend(schema: dict[str, Any], steps: int) -> None:
    """Count `steps` where the schema is metered."""
    if isinstance(schema, _MeteredSchema):
        schema.spend(steps)


@contextlib.contextmanager
def bounded_walks(verdict: Verdict) -> Generator[None]:
    """Fail `schema-too-complex` once the checks inside walk the schema too far."""
    try:
        yield
    except _SchemaBudgetError:
        verdict.fail(
            "schema-too-complex",
            "config: the changed keys take too many steps through the config "
            "schema to check",
        )


def _resolve_ref(schema: dict[str, Any], node: Any) -> dict[str, Any] | None:
    """Return the node with its local `$ref` chain followed.

    The result is None when it is not a schema object, the ref does not resolve
    or the chain is longer than `_MAX_REF_HOPS`.
    """
    for _ in range(_MAX_REF_HOPS + 1):
        if not isinstance(node, dict):
            return None
        ref = node.get("$ref")
        parts = ref.removeprefix("#/").split("/") if isinstance(ref, str) else []
        _spend(schema, 1 + len(parts))
        if not parts:
            return node
        target: Any = schema
        for part in parts:
            if not isinstance(target, dict) or part not in target:
                return None
            target = target[part]
        node = target
    return None


def _alternatives(node: dict[str, Any]) -> list[Any]:
    """Return the node's own anyOf/oneOf list."""
    alts = node.get("anyOf") or node.get("oneOf")
    return alts if isinstance(alts, list) else []


def _objects(document: Any) -> Iterator[dict[str, Any]]:
    """Yield every object in a JSON document."""
    stack = [document]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            yield item
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)


def has_bounded_alternatives(schema: dict[str, Any], limit: int = 100) -> bool:
    """Whether no schema object flattens into more than `limit` alternatives.

    Also False for alternatives that lead back to themselves or nest too deep,
    for an overlong `$ref` and for refs that take too many steps to follow.
    """
    try:
        return _bounded_alternatives(_MeteredSchema(schema), limit)
    except _SchemaBudgetError:
        return False


def _bounded_alternatives(schema: _MeteredSchema, limit: int) -> bool:
    # Per object: its flattened alternatives and the longest chain of them.
    sizes: dict[int, tuple[int, int]] = {}
    expanding: set[int] = set()
    # Checked before any ref is followed.
    refs = (node.get("$ref") for node in _objects(schema))
    if any(isinstance(ref, str) and len(ref) > _MAX_REF_LENGTH for ref in refs):
        return False
    for root in _objects(schema):
        stack = [root]
        while stack:
            node = stack[-1]
            if id(node) in sizes:
                stack.pop()
                continue
            alts = _alternatives(node)
            if len(alts) > limit:
                return False
            resolved = (_resolve_ref(schema, alt) for alt in alts)
            children = [child for child in resolved if child is not None]
            pending = [child for child in children if id(child) not in sizes]
            if pending:
                expanding.add(id(node))
                if any(id(child) in expanding for child in pending):
                    return False
                stack.extend(pending)
                continue
            # Unresolved alternatives count too, as every walk iterates them.
            count = len(alts) + sum(sizes[id(child)][0] for child in children)
            depth = max((sizes[id(child)][1] + 1 for child in children), default=0)
            if count > limit or depth > _MAX_ALTERNATIVE_DEPTH:
                return False
            sizes[id(node)] = (count, depth)
            expanding.discard(id(node))
            stack.pop()
    return True


def _branches(schema: dict[str, Any], node: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the node plus its anyOf/oneOf alternatives.

    Refs are resolved and nested alternatives flattened.
    """
    out = [node]
    for alt in _alternatives(node):
        resolved = _resolve_ref(schema, alt)
        if resolved is not None:
            out.extend(_branches(schema, resolved))
    return out


def _properties(branch: dict[str, Any]) -> dict[str, Any]:
    """Return the properties a branch names."""
    props = branch.get("properties")
    return props if isinstance(props, dict) else {}


def _child_node(
    schema: dict[str, Any],
    branch: dict[str, Any],
    part: str,
    *,
    gated: bool,
) -> dict[str, Any] | None:
    """Return the node one segment of a key lands on under one branch."""
    props = branch.get("properties")
    extra = branch.get("additionalProperties")
    if isinstance(props, dict) and part in props:
        return _resolve_ref(schema, props[part])
    if isinstance(extra, dict):
        return _resolve_ref(schema, extra)
    if extra is not True:
        return None
    return _GATED if props and gated else _OPEN


def _walk(
    schema: dict[str, Any], parts: Sequence[str], *, gated: bool
) -> Iterator[list[dict[str, Any]]]:
    """Yield the schema nodes each further segment lands on, up to the first none.

    One pass from the root, as a key can be deep. `_GATED` stands for a node that
    only the default config can admit, which the caller settles.
    """
    frontier = [schema]
    for part in parts:
        # By identity, as branches of a recursive schema lead to the same node.
        nxt: dict[int, dict[str, Any]] = {}
        for node in frontier:
            if node is _GATED:
                nxt[id(node)] = node
                continue
            for branch in _branches(schema, node):
                child = _child_node(schema, branch, part, gated=gated)
                if child is not None:
                    nxt[id(child)] = child
        if not nxt:
            return
        frontier = list(nxt.values())
        yield frontier


def schema_nodes(
    schema: dict[str, Any],
    key: str | Sequence[str],
    default_cfg: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Return the schema nodes a key lands on, empty when not admitted.

    `key` is dotted, or its exact segments, each of which may hold a dot.

    An `additionalProperties: true` block that also names properties admits
    only a key whose full dotted path is in the default config, and returns
    `_GATED`: the schema says nothing about its value, so the caller falls
    back to the default's type.
    """
    parts = key.split(".") if isinstance(key, str) else key
    walked = list(_walk(schema, parts, gated=default_cfg is not None))
    if len(walked) < len(parts):
        return []
    nodes = walked[-1] if walked else [schema]
    if any(node is _GATED for node in nodes) and (
        deep_get(default_cfg, ".".join(parts)) is MISSING
    ):
        return [node for node in nodes if node is not _GATED]
    return nodes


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
        accepted = _JSON_TYPES.get(name, ()) if isinstance(name, str) else ()
        if isinstance(value, bool):
            if bool in accepted:
                return True
        elif accepted and isinstance(value, accepted) and bool not in accepted:
            return True
    return False


def _size(value: Any) -> int:
    """Count the nodes of a JSON value."""
    count, stack = 0, [value]
    while stack:
        item = stack.pop()
        count += 1
        if isinstance(item, dict):
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return count


def _schema_allows(
    schema: dict[str, Any], nodes: list[dict[str, Any]], value: Any
) -> bool:
    """Whether some anyOf/oneOf branch of the nodes accepts `value`.

    A branch's `const` or `enum` decides before its `type`.
    """
    # By identity, as comparing a large value with the same branch again adds up.
    tried: set[int] = set()
    size = _size(value)
    for node in nodes:
        if node is _OPEN:
            return True
        if node is _GATED:
            continue
        for alt in _alternatives(node):
            branch = _resolve_ref(schema, alt)
            if branch is None or id(branch) in tried:
                continue
            tried.add(id(branch))
            enum, types = branch.get("enum"), branch.get("type")
            entries = [*(enum if isinstance(enum, list) else ()), branch.get("const")]
            # Only two collections are compared node by node.
            large = sum(isinstance(entry, list | dict) for entry in entries)
            names = len(types) if isinstance(types, list) else 0
            _spend(schema, len(entries) + large * size + names)
            if _branch_allows(branch, value):
                return True
    return False


def consumer_name(key: str | Sequence[str]) -> str:
    """Return the name a script reads a key by, given dotted or as its segments.

    A year (`co2.2030`) is looked up by the script, so the name above it counts.
    """
    parts = key.split(".") if isinstance(key, str) else key
    return next((p for p in reversed(parts) if not p.lstrip("-").isdigit()), parts[-1])


def _map_block(
    schema: dict[str, Any],
    key: str | Sequence[str],
    default_cfg: dict[str, Any] | None,
) -> str | None:
    """Return the dotted path of the named key above the map entry `key` addresses.

    An entry the schema admits without naming it can be data, such as a row of the
    cost table, which a script applies without spelling it out. None when only the
    default config admits the key.
    """
    nodes = schema_nodes(schema, key, default_cfg)
    if not nodes or any(node is _GATED for node in nodes):
        return None
    parts = key.split(".") if isinstance(key, str) else key
    named = 0
    parents = [schema]
    walk = _walk(schema, parts, gated=default_cfg is not None)
    for depth, (part, children) in enumerate(zip(parts, walk, strict=True), start=1):
        if any(
            part in _properties(branch)
            for parent in parents
            for branch in _branches(schema, parent)
        ):
            named = depth
        parents = children
    return ".".join(parts[:named]) or None


def _map_depth(parts: Sequence[str], default_cfg: dict[str, Any] | None) -> int:
    """Return how many segments address the innermost default block above a key."""
    node: Any = default_cfg
    for depth, part in enumerate(parts[:-1]):
        node = deep_get(node, part)
        if not isinstance(node, dict):
            return depth
    return len(parts) - 1


def _map_path(key: str, maps: "ConfigMaps") -> str | None:
    """Return the dotted path of the map around `key`, None when there is none.

    It is the innermost block the default config holds, from the parent of `key`
    up to the named key above the entry.
    """
    if maps.schema is None:
        return None
    block = _map_block(maps.schema, key, maps.default_cfg)
    if block is None or block == key:
        return None
    parts = key.split(".")
    depth = _map_depth(parts, maps.default_cfg)
    return ".".join(parts[:depth]) if depth > block.count(".") else None


def _known_names(
    path: str, schema: dict[str, Any] | None, default_cfg: dict[str, Any] | None
) -> dict[str, None]:
    """Return the names the default config and the schema list directly in `path`."""
    entries = deep_get(default_cfg, path) if path else default_cfg
    names = dict.fromkeys(map(str, entries) if isinstance(entries, dict) else ())
    if schema is not None:
        for node in schema_nodes(schema, path, default_cfg) if path else [schema]:
            for branch in _branches(schema, node):
                props = _properties(branch)
                _spend(schema, len(props))
                names.update(dict.fromkeys(props))
    return names


class ConfigMaps:
    """What one check knows of the config: its schema, defaults and readers.

    A map's names and how code reads it are worked out once, not per changed key.
    """

    def __init__(
        self,
        schema: dict[str, Any] | None,
        default_cfg: dict[str, Any] | None,
        consumers: ConsumerIndex | None,
        newly_read: EditIndex | None = None,
        newly_quoted: QuoteIndex | None = None,
    ) -> None:
        """Hold what the caller loaded, None for what the checkout lacks."""
        self.schema = None if schema is None else _MeteredSchema(schema)
        self.default_cfg = default_cfg
        self.consumers = consumers
        self.newly_read = newly_read
        self.newly_quoted = newly_quoted
        self.names = cache(self._names)
        self.is_fixed = cache(self._is_fixed)
        self.holds_options = cache(self._holds_options)
        self.reads_as_data = cache(self._reads_as_data)
        self.reads_by_name = cache(self._reads_by_name)
        self._to_compare = _MAX_COMPARED

    def _names(self, path: str) -> dict[str, None]:
        return _known_names(path, self.schema, self.default_cfg)

    def is_read(self, token: Search) -> bool:
        """Whether some workflow code holds `token`."""
        return self.consumers is not None and bool(self.consumers(token))

    def _reads(self, how: re.Pattern[str], *names: str) -> bool:
        return self.is_read(Read(how, names))

    def reads_beneath(self, path: str, entry: str, *, assigned: bool = False) -> bool:
        """Whether code reads `entry` directly beneath the name of `path`.

        With `assigned`, also beneath a name that the map is assigned to.
        """
        return self.is_read(Read(_BENEATH, (path.rpartition(".")[2], entry), assigned))

    def _reads_as_data(self, path: str) -> bool:
        """Whether code loops over the map at `path` or looks it up by a variable."""
        return self.is_read(EntriesRead(path.rpartition(".")[2]))

    def _reads_by_name(self, path: str) -> bool:
        """Whether code reads the entries of `path` by name alone, in plain sight.

        A map that code passes on whole can be read under a name unknown here.
        """
        entries = map(str, deep_get(self.default_cfg, path))
        return (
            not self.reads_as_data(path)
            and not self.is_read(PassedOn(path.rpartition(".")[2]))
            and any(self.reads_beneath(path, entry, assigned=True) for entry in entries)
        )

    def _is_fixed(self, path: str) -> bool:
        """Whether code reads the map at `path` as one with a fixed set of names.

        Any doubt leaves it open.
        """
        entries = [str(entry) for entry in deep_get(self.default_cfg, path)]
        if len(entries) <= 1 or any(map(_NUMBER.fullmatch, entries)):
            return False
        name = path.rpartition(".")[2]
        return (
            not self._reads(_WHOLE, name)
            and self._reads(_BY_VARIABLE, name)
            and all(self._reads(QUOTED, entry) for entry in entries)
        )

    def _holds_options(self, path: str) -> bool:
        """Whether scripts read the entries of `path` by name.

        New ones need a reader then.
        """
        entries = [str(entry) for entry in deep_get(self.default_cfg, path)]
        beneath = (self.reads_beneath(path, entry) for entry in entries)
        # A single entry proves little, it can be the one row of a map.
        several = len(entries) > 1
        # A loop applies any entry, unless code spells out every one it knows.
        if self.reads_as_data(path):
            return several and all(beneath)
        return any(beneath) or (
            several and all(self._reads(_LOOKED_UP, entry) for entry in entries)
        )

    def may_compare(self, cost: int) -> bool:
        """Take `cost` characters off what this check compares for its hints."""
        self._to_compare -= cost
        return self._to_compare >= 0

    def closest(self, name: str, path: str, n: int, cutoff: float) -> list[str]:
        """Return the names in `path` most like `name`, none once over budget."""
        if self._to_compare < 0:
            return []
        names = self.names(path)
        if not self.may_compare(sum(map(len, names))):
            return []
        return get_close_matches(name[:_MAX_MATCHED], names, n=n, cutoff=cutoff)

    def listed(self, name: str, path: str) -> str:
        """Return other known names in `path`, those most like `name` first."""
        close = self.closest(name, path, _MAX_LISTED + 1, 0.0)
        others = (known for known in close or self.names(path) if known != name)
        return ", ".join(islice(others, _MAX_LISTED))


def unlisted_entry(
    key: str | Sequence[str], maps: ConfigMaps
) -> tuple[str, str] | None:
    """Return the entry of a map that nothing knows or reads, with the map's path.

    `key` is dotted, or its exact segments. The map is the innermost block above
    it that the default config holds, and one with fixed names or of options.
    """
    parts = key.split(".") if isinstance(key, str) else key
    if maps.schema is None or _map_block(maps.schema, parts, maps.default_cfg) is None:
        return None
    depth = _map_depth(parts, maps.default_cfg)
    if not depth:
        return None
    path, entry = ".".join(parts[:depth]), parts[depth]
    if entry in maps.names(path) or maps.reads_beneath(path, entry):
        return None
    if maps.is_fixed(path):
        return entry, path
    if entry.lstrip("-").isdigit() or not maps.holds_options(path):
        return None
    if maps.reads_by_name(path):
        read = maps.reads_beneath(path, entry, assigned=True)
    else:
        read = maps.is_read(entry) or maps.is_read(consumer_name(parts[depth:]))
    return None if read else (entry, path)


def _suggestion(key: str, maps: ConfigMaps) -> str:
    """Return a hint at the sibling of `key` spelled most like it, if any is close."""
    parent, _, leaf = key.rpartition(".")
    close = [name for name in maps.closest(leaf, parent, 2, 0.6) if name != leaf]
    if not close:
        return ""
    return f"; did you mean '{f'{parent}.' if parent else ''}{close[0]}'?"


def nested_suggestion(parent: str, key: str, maps: ConfigMaps) -> str:
    """Return a hint at the nested path below `parent` spelled most like `key`."""
    if not maps.may_compare(_MAX_PATHS):
        return ""
    paths = [parent]
    left = _MAX_PATHS
    for _ in key.split("."):
        deeper = (
            f"{path}.{name}"
            for path in paths
            for name in _known_names(path, maps.schema, maps.default_cfg)
            if "." not in name
        )
        paths = list(islice(deeper, left + 1))
        left -= len(paths)
        if not paths or left < 0:
            return ""
    nested = [path.removeprefix(f"{parent}.") for path in paths]
    close = get_close_matches(key[:_MAX_MATCHED], nested, n=1)
    if not close or close[0] == key:
        return ""
    return f"; did you mean '{close[0]}'?"


def _check_declared(
    addr: str,
    key: str,
    value: Any,
    maps: ConfigMaps,
    verdict: Verdict,
) -> None:
    """Check that the key exists and its value fits.

    The schema decides existence, except that under named properties beside
    `additionalProperties: true` the default config decides too. Without a
    schema the default config decides. A key the default lacks gets no type check.
    """
    schema, default_cfg = maps.schema, maps.default_cfg
    default = MISSING if default_cfg is None else deep_get(default_cfg, key)
    nodes: list[dict[str, Any]] = []
    if schema is not None:
        nodes = schema_nodes(schema, key, default_cfg)
        if not nodes:
            verdict.fail(
                "key-not-in-schema",
                f"{addr}: '{key}' is not in the model's config schema -- "
                "never introduce a new key"
                f"{_suggestion(key, maps)}",
            )
            return
        verdict.ok("key-exists", f"{addr}: '{key}' found in the config schema")
    elif default_cfg is not None:
        if default is MISSING:
            verdict.fail(
                "key-not-in-schema",
                f"{addr}: '{key}' does not exist in the model's default "
                "config -- never introduce a new key"
                f"{_suggestion(key, maps)}",
            )
            return
        verdict.ok(
            "key-exists", f"{addr}: '{key}' found (default: {reprlib.repr(default)})"
        )

    if default is MISSING:
        return
    if not type_compatible(default, value) and not (
        schema is not None and _schema_allows(schema, nodes, value)
    ):
        verdict.fail(
            "type-mismatch",
            f"{addr}: '{key}' default is {type(default).__name__} but "
            f"new value {reprlib.repr(value)} is {type(value).__name__}",
        )


def _refuse_too_many(verdict: Verdict, count: int) -> bool:
    """Fail a config changing more keys than are checked, and say whether it did."""
    if count <= MAX_CHANGED_KEYS:
        return False
    verdict.fail(
        "too-many-changes",
        f"config: {count} keys are changed, at most {MAX_CHANGED_KEYS} are checked",
    )
    return True


def _refuse_too_long(verdict: Verdict, paths: Iterable[Sequence[Any]]) -> bool:
    """Fail a config changing a key too long to check, and say whether it did."""
    # Summed, as joining many long paths is slow in itself.
    lengths = (sum(len(str(part)) + 1 for part in path) - 1 for path in paths)
    longest = max(lengths, default=0)
    if longest <= MAX_KEY_LENGTH:
        return False
    verdict.fail(
        "key-too-long",
        f"config: a changed key has {longest} characters, at most {MAX_KEY_LENGTH} "
        "are checked",
    )
    return True


def refuse_unbounded(
    verdict: Verdict,
    leaves: Sequence[tuple[Any, ...]],
    default_cfg: dict[str, Any] | None,
) -> bool:
    """Fail a config whose changed `leaves` cost too much to check, and say so."""
    return (
        _refuse_too_many(verdict, len(leaves))
        or _refuse_too_long(verdict, leaves)
        # One leaf can have a dotted key at each level above it.
        or _refuse_too_many(verdict, len(_dotted_keys(leaves, default_cfg)))
    )


def _undeclared_names(
    key: str, default_cfg: dict[str, Any] | None, schema: dict[str, Any] | None
) -> list[str]:
    """Return the names in `key` from the first segment the workflow does not declare.

    A year is no name, a script looks it up.
    """

    def declared(dotted: str) -> bool:
        if schema is not None:
            return bool(schema_nodes(schema, dotted, default_cfg))
        return deep_get(default_cfg, dotted) is not MISSING

    parts = key.split(".")
    # Nothing below an undeclared segment is declared.
    prefixes = [parts[:end] for end in range(1, len(parts))]
    first = bisect_left(prefixes, 1, key=lambda names: not declared(".".join(names)))
    return [p for p in parts[first:] if not p.lstrip("-").isdigit()]


def check_key(
    addr: str,
    key: str,
    value: Any,
    maps: ConfigMaps,
    verdict: Verdict,
) -> None:
    """Check one dotted key, which a workflow edit can admit by reading it anew."""
    checked = Verdict(checker=verdict.checker)
    _check_as_known(addr, key, value, maps, checked)
    unlisted = unlisted_entry(key, maps)
    undeclared = any(f.code == "key-not-in-schema" for f in checked.findings)
    if maps.newly_read and (unlisted or undeclared):
        new = _undeclared_names(key, maps.default_cfg, maps.schema)
        # An open entry schema declares the entry, which the map does not know.
        if unlisted:
            new.append(unlisted[0])
        if file := maps.newly_read(key, new):
            verdict.ok(
                "key-read-by-edit", f"{addr}: '{key}' is read by the edited {file}"
            )
            return
    verdict.merge(checked)


def _check_as_known(
    addr: str,
    key: str,
    value: Any,
    maps: ConfigMaps,
    verdict: Verdict,
) -> None:
    """Check that one dotted key exists, takes the value and is read."""
    _check_declared(addr, key, value, maps, verdict)
    if (consumers := maps.consumers) is None:
        verdict.warn(
            "no-model-checkout",
            f"{addr}: model checkout absent -- consumer check skipped",
        )
        return
    unlisted = unlisted_entry(key, maps)
    if unlisted and maps.is_fixed(unlisted[1]):
        verdict.fail(
            "unlisted-name",
            f"{addr}: '{key}' is not a name the workflow knows there -- "
            f"known names: {maps.listed(*unlisted)}",
        )
        return
    name = consumer_name(key)
    hits = consumers(name)
    options = unlisted[1] if unlisted else None
    if (
        not hits
        and not options
        and maps.schema is not None
        and (block := _map_block(maps.schema, key, maps.default_cfg))
    ):
        path = _map_path(key, maps)
        if path and maps.holds_options(path):
            options = path
        else:
            name = block.rpartition(".")[2]
            hits = consumers(name)
    elif not hits and maps.schema is None:
        parts = key.split(".")
        path = ".".join(parts[: _map_depth(parts, maps.default_cfg)])
        if path and maps.reads_as_data(path):
            name = path.rpartition(".")[2]
            hits = consumers(name)
    if options:
        entry = key.removeprefix(f"{options}.").partition(".")[0]
        known = maps.listed(entry, options)
        verdict.fail(
            "dead-key",
            f"{addr}: no script/rule reads '{key}' -- the run would succeed while "
            f"silently ignoring this change; known names: {known}",
        )
    elif not hits:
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


def changed_keys(
    reference: Mapping[Any, Any], study: Mapping[Any, Any]
) -> list[tuple[str, Any]]:
    """Return the dotted key and value of every leaf of `study` that differs.

    A key holding a dot has no dotted address, so its parent stands for it.
    """
    changed: dict[str, Any] = {}
    for path, _, value in changed_leaves(study, reference):
        parts = [str(part) for part in path]
        cut = next((i for i, part in enumerate(parts) if "." in part), None)
        if cut == 0:
            changed[parts[0]] = study[path[0]]
        elif cut is not None:
            parent = ".".join(parts[:cut])
            changed[parent] = deep_get(study, parent)
        else:
            changed[".".join(parts)] = value
    return list(changed.items())


def _admits_dotted(
    path: tuple[str, ...],
    maps: ConfigMaps,
) -> bool:
    """Whether the schema admits the last segment of `path`, a key holding a dot."""
    if maps.schema is None or not schema_nodes(maps.schema, path, maps.default_cfg):
        return False
    if maps.consumers is None:
        return True
    unlisted = unlisted_entry(path, maps)
    # An unlisted entry higher up is judged on its own.
    return unlisted is None or unlisted[0] != path[-1]


def _dotted_keys(
    leaves: Iterable[tuple[Any, ...]], default_cfg: dict[str, Any] | None
) -> list[tuple[str, ...]]:
    """Return the path of each nested key holding a dot that the default lacks."""
    found: dict[tuple[str, ...], None] = {}
    for leaf in leaves:
        node: Any = default_cfg
        for i, part in enumerate(leaf):
            node = node.get(part, MISSING) if isinstance(node, dict) else MISSING
            if i and node is MISSING and isinstance(part, str) and "." in part:
                found[tuple(map(str, leaf[: i + 1]))] = None
    return list(found)


def _check_dotted_keys(
    addr: str,
    leaves: Iterable[tuple[Any, ...]],
    maps: ConfigMaps,
    verdict: Verdict,
) -> None:
    """Refuse each nested key holding a dot that nothing reads as written.

    A dotted key the default config itself holds is a real one.
    """
    schema, default_cfg = maps.schema, maps.default_cfg
    for path in _dotted_keys(leaves, default_cfg):
        parent, key = ".".join(path[:-1]), path[-1]
        dotted = f"{parent}.{key}"
        if deep_get(default_cfg, dotted) is MISSING and not (
            schema is not None and declares_key(schema, dotted)
        ):
            if _admits_dotted(path, maps):
                continue
            # Ahead of listing the edits, which can fail the verdict.
            if schema is None and default_cfg is None:
                continue
            if maps.newly_quoted and (file := maps.newly_quoted(key)):
                verdict.ok(
                    "key-read-by-edit",
                    f"{addr}: '{key}' is read by the edited {file}",
                )
                continue
        _refuse_dotted(addr, verdict, key, nested_suggestion(parent, key, maps))


def _refuse_dotted(addr: str, verdict: Verdict, key: str, hint: str = "") -> None:
    verdict.fail(
        "dotted-key",
        f"{addr}: '{key}' is one key containing a dot, which nothing reads: "
        f"nest it{hint}",
    )


def check_leaves(
    addr: str,
    reference: Mapping[Any, Any],
    study: Mapping[Any, Any],
    leaves: Iterable[tuple[Any, ...]],
    maps: ConfigMaps,
    verdict: Verdict,
) -> None:
    """Check the paths `leaves` at which the config `study` differs from `reference`."""
    _check_dotted_keys(addr, leaves, maps, verdict)
    for key, value in changed_keys(reference, study):
        if "." in key and key in study:
            _refuse_dotted(addr, verdict, key)
            continue
        check_key(addr, key, value, maps, verdict)


def check_config_static(
    changes: Sequence[ConfigChange],
    *,
    schema: dict[str, Any] | None,
    default_cfg: dict[str, Any] | None,
    consumers: ConsumerIndex | None,
    newly_read: EditIndex | None = None,
    newly_quoted: QuoteIndex | None = None,
) -> Verdict:
    """Validate the changes' config surface.

    Pure: changes and what the caller loaded in, verdict out. `consumers=None`
    means no model checkout, `newly_read=None` no workflow edits. A change that
    sets a block is checked by each name in it that differs from the default.
    """
    verdict = Verdict(checker="config-static")
    # Ahead of nesting them, which goes as deep as a key has dots.
    if _refuse_too_long(verdict, (change.key.split(".") for change in changes)):
        return verdict
    defaults = default_cfg or {}
    nested: list[dict[str, Any]] = []
    leaves: list[list[tuple[Any, ...]]] = []
    for change in changes:
        config: dict[str, Any] = {}
        deep_set(config, change.key, change.value, like=defaults)
        nested.append(config)
        leaves.append([path for path, _, _ in changed_leaves(config, defaults)])
    # A change back to the default has no leaf and is checked by its own key.
    checked = [
        path
        for change, paths in zip(changes, leaves, strict=True)
        for path in paths or [tuple(change.key.split("."))]
    ]
    if refuse_unbounded(verdict, checked, default_cfg):
        return verdict
    maps = ConfigMaps(schema, default_cfg, consumers, newly_read, newly_quoted)
    with bounded_walks(verdict):
        for index, change in enumerate(changes):
            addr = f"changes/{index}"
            if leaves[index]:
                check_leaves(
                    addr, defaults, nested[index], leaves[index], maps, verdict
                )
            else:
                check_key(addr, change.key, change.value, maps, verdict)
    return verdict
