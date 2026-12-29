"""Each string, list and mapping a request body can carry has a size limit."""

import re
from pathlib import Path
from typing import Any

import pytest

from tests.support.app import build_both_modes

_ANNOTATIONS = {
    "title",
    "description",
    "default",
    "examples",
    "deprecated",
    "readOnly",
    "writeOnly",
}
_CHOICE = {"enum", "const", "type"}
_UNIONS = ("anyOf", "oneOf", "allOf")
_NUMBER = _CHOICE | {
    "format",
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "multipleOf",
}
# The keywords the walker understands, per type. Any other is reported.
_KEYWORDS = {
    None: _CHOICE,
    "null": _CHOICE,
    "boolean": _CHOICE,
    "integer": _NUMBER,
    "number": _NUMBER,
    "string": _CHOICE
    | {
        "format",
        "pattern",
        "minLength",
        "maxLength",
        "contentMediaType",
        "contentEncoding",
    },
    "array": {"type", "items", "prefixItems", "minItems", "maxItems", "uniqueItems"},
    "object": {
        "type",
        "properties",
        "required",
        "additionalProperties",
        "propertyNames",
        "minProperties",
        "maxProperties",
        "x-max-bytes",
    },
}


def _bounds_length(pattern: str) -> bool:
    """Whether a pattern is anchored and has no open-ended repetition."""
    # Escapes and classes hold `*`, `+` and `|` as plain characters.
    bare = re.sub(r"\\.|\[(?:\\.|[^\]])*\]", "x", pattern)
    if re.search(r"[*+]|\{\d*,\}", bare):
        return False
    # An alternative outside every group escapes the anchors.
    top, groups = bare, 1
    while groups:
        top, groups = re.subn(r"\([^()]*\)", "x", top)
    return top.startswith("^") and top.endswith("$") and "|" not in top


def _is_limited_string(schema: dict[str, Any]) -> bool:
    return (
        bool({"maxLength", "enum", "const"} & schema.keys())
        or schema.get("format") in {"uuid", "date-time", "binary"}
        or schema.get("contentMediaType") == "application/octet-stream"
        or _bounds_length(schema.get("pattern", ""))
    )


class _Walker:
    """Walks request schemas and collects what has no limit. Fails closed."""

    def __init__(self, components: dict[str, Any]) -> None:
        self.components = components
        self.found: set[str] = set()
        self._models: set[tuple[str, bool]] = set()
        self._open: set[tuple[str, bool]] = set()

    def walk(self, schema: Any, where: str, *, bounded: bool = False) -> None:
        """Check one schema. `bounded` is set inside a mapping with a byte limit."""
        if schema is True:
            schema = {}
        if not isinstance(schema, dict):
            self.found.add(f"{where}: unknown schema {schema!r}")
            return
        keys = schema.keys() - _ANNOTATIONS
        union = next((word for word in _UNIONS if word in keys), None)
        if "$ref" in keys:
            self._known(keys, {"$ref"}, where)
            self._follow(schema["$ref"], where, bounded=bounded)
        elif union:
            self._known(keys, {union, "discriminator"}, where)
            if not schema[union]:
                self.found.add(f"{where}: unknown empty {union}")
            for branch in schema[union]:
                self.walk(branch, where, bounded=bounded)
        elif not keys:
            if not bounded:
                self.found.add(f"{where}: untyped value needs a type")
        else:
            self._typed(schema, keys, where, bounded=bounded)

    def _known(self, keys: set[str], known: set[str], where: str) -> None:
        if unknown := keys - known:
            self.found.add(f"{where}: unknown keywords {sorted(unknown)}")

    def _follow(self, ref: str, where: str, *, bounded: bool) -> None:
        name = ref.removeprefix("#/components/schemas/")
        if name not in self.components:
            self.found.add(f"{where}: unknown ref {ref}")
            return
        target = self.components[name]
        key = (name, bounded)
        if "properties" in target:
            # A model names its own fields, so one visit reports them all.
            if key not in self._models:
                self._models.add(key)
                self.walk(target, name, bounded=bounded)
        elif key not in self._open:
            self._open.add(key)
            self.walk(target, where, bounded=bounded)
            self._open.remove(key)

    def _typed(
        self, schema: dict[str, Any], keys: set[str], where: str, *, bounded: bool
    ) -> None:
        kind = schema.get("type")
        if not isinstance(kind, str | None) or kind not in _KEYWORDS:
            self.found.add(f"{where}: unknown type {kind!r}")
            return
        self._known(keys, _KEYWORDS[kind], where)
        if kind is None and not {"enum", "const"} & keys:
            self.found.add(f"{where}: unknown schema without a type")
        elif kind == "string" and not _is_limited_string(schema):
            self.found.add(f"{where}: string needs maxLength")
        elif kind == "array":
            self._list(schema, where, bounded=bounded)
        elif kind == "object" and "properties" in schema:
            self._model(schema, where, bounded=bounded)
        elif kind == "object":
            self._mapping(schema, where, bounded=bounded)

    def _list(self, schema: dict[str, Any], where: str, *, bounded: bool) -> None:
        if "maxItems" not in schema:
            self.found.add(f"{where}: list needs maxItems")
        prefix = schema.get("prefixItems", [])
        for index, item in enumerate(prefix):
            self.walk(item, f"{where}[{index}]", bounded=bounded)
        # A tuple that admits no further items needs no `items`.
        if "items" in schema or not prefix or schema.get("maxItems", 0) > len(prefix):
            self.walk(schema.get("items", {}), f"{where}[]", bounded=bounded)

    def _model(self, schema: dict[str, Any], where: str, *, bounded: bool) -> None:
        if schema.get("additionalProperties", False) is not False:
            self.found.add(f"{where}: model allows extra fields")
        for name, field in schema["properties"].items():
            self.walk(field, f"{where}.{name}", bounded=bounded)

    def _mapping(self, schema: dict[str, Any], where: str, *, bounded: bool) -> None:
        values = schema.get("additionalProperties", {})
        if values is False:
            return
        if "maxProperties" not in schema:
            self.found.add(f"{where}: mapping needs maxProperties")
        keys = schema.get("propertyNames", {})
        if "$ref" not in keys:
            keys = {"type": "string"} | keys
        self.walk(keys, f"{where}{{key}}")
        bounded = bounded or "x-max-bytes" in schema
        self.walk(values, f"{where}{{value}}", bounded=bounded)


def unlimited(spec: dict[str, Any]) -> list[str]:
    """One line for each part of a request body of `spec` that has no limit."""
    walker = _Walker(spec.get("components", {}).get("schemas", {}))
    for path, item in spec["paths"].items():
        for method, operation in item.items():
            if not isinstance(operation, dict) or "requestBody" not in operation:
                continue
            where = f"{method} {path}"
            content = operation["requestBody"].get("content")
            if not content:
                walker.found.add(f"{where}: unknown request body without content")
                continue
            for media, body in content.items():
                if "schema" in body:
                    walker.walk(body["schema"], f"{where} body")
                else:
                    walker.found.add(
                        f"{where} {media}: unknown request body without a schema"
                    )
    return sorted(walker.found)


def _spec(field: Any, **components: Any) -> dict[str, Any]:
    """A document whose one request body is a model ``Body`` with one ``field``."""
    body = {"type": "object", "properties": {"field": field}}
    content = {"application/json": {"schema": {"$ref": "#/components/schemas/Body"}}}
    return {
        "paths": {"/x": {"post": {"requestBody": {"content": content}}}},
        "components": {"schemas": {"Body": body, **components}},
    }


_SHORT = {"type": "string", "maxLength": 8}
_OPEN = {"type": "string"}
_KEYS = {"maxLength": 8}


def _mapping(**over: Any) -> dict[str, Any]:
    base = {
        "type": "object",
        "maxProperties": 2,
        "propertyNames": _KEYS,
        "additionalProperties": _SHORT,
    }
    return {k: v for k, v in (base | over).items() if v is not None}


@pytest.mark.parametrize(
    ("field", "expected"),
    [
        pytest.param(_OPEN, "Body.field: string", id="string"),
        pytest.param(
            {"type": "string", "format": "email"}, "Body.field: string", id="email"
        ),
        pytest.param({"type": "array", "items": _SHORT}, "maxItems", id="list"),
        pytest.param(
            {"type": "array", "maxItems": 2, "items": _OPEN},
            "Body.field[]: string",
            id="list-item",
        ),
        pytest.param(
            {"type": "array", "maxItems": 2}, "Body.field[]: untyped", id="bare-list"
        ),
        pytest.param(
            {"type": "array", "maxItems": 2, "prefixItems": [_SHORT, _OPEN]},
            "Body.field[1]: string",
            id="tuple",
        ),
        pytest.param(_mapping(maxProperties=None), "maxProperties", id="mapping"),
        pytest.param(
            _mapping(propertyNames=None), "Body.field{key}: string", id="mapping-key"
        ),
        pytest.param(
            _mapping(additionalProperties=_OPEN),
            "Body.field{value}: string",
            id="mapping-value",
        ),
        pytest.param(
            _mapping(additionalProperties=True),
            "Body.field{value}: untyped",
            id="untyped-mapping-value",
        ),
        pytest.param({}, "Body.field: untyped", id="untyped"),
        pytest.param({"type": "object"}, "maxProperties", id="bare-object"),
        *[
            pytest.param(
                {"type": "string", "pattern": pattern}, "Body.field: string", id=name
            )
            for name, pattern in [
                ("star", "^a*$"),
                ("plus", "^[a-z]+$"),
                ("open-brace", "^a{2,}$"),
                ("unanchored", "\\S"),
                ("alternation", "^a|b$"),
            ]
        ],
        *[
            pytest.param(
                {word: [_SHORT, _OPEN]}, "Body.field: string", id=f"union-{word}"
            )
            for word in ("anyOf", "oneOf", "allOf")
        ],
        pytest.param({"not": _SHORT}, "unknown", id="unknown-keyword"),
        pytest.param({"type": ["string", "null"]}, "unknown", id="type-list"),
        pytest.param(_SHORT | {"anyOf": [_SHORT]}, "unknown", id="union-sibling"),
        pytest.param({"anyOf": []}, "unknown", id="empty-union"),
    ],
)
def test_walker_reports_a_missing_limit(field: Any, expected: str) -> None:
    found = unlimited(_spec(field))
    assert any(expected in line for line in found), found


@pytest.mark.parametrize(
    "field",
    [
        pytest.param(_SHORT, id="string"),
        pytest.param({"type": "string", "enum": ["a"]}, id="enum"),
        pytest.param({"type": "string", "const": "a"}, id="const"),
        pytest.param({"type": "string", "format": "uuid"}, id="uuid"),
        pytest.param({"type": "string", "format": "date-time"}, id="date-time"),
        pytest.param({"type": "string", "format": "binary"}, id="binary"),
        pytest.param(
            {"type": "string", "contentMediaType": "application/octet-stream"},
            id="upload",
        ),
        pytest.param(
            {"type": "string", "pattern": "^#[0-9a-f+*]{6}\\+$"}, id="bounded-pattern"
        ),
        pytest.param(
            {"type": "string", "pattern": "^([0-9a-f]{4}|[0-9a-f]{8})$"},
            id="grouped-alternation",
        ),
        pytest.param({"anyOf": [_SHORT, {"type": "null"}]}, id="optional"),
        pytest.param({"type": "array", "maxItems": 2, "items": _SHORT}, id="list"),
        pytest.param(_mapping(), id="mapping"),
        pytest.param(
            _mapping(additionalProperties=True, **{"x-max-bytes": 9}), id="byte-bounded"
        ),
    ],
)
def test_walker_passes_a_limited_field(field: Any) -> None:
    assert unlimited(_spec(field)) == []


def test_walker_names_the_field_of_a_nested_model_in_a_union() -> None:
    inner = {"type": "object", "properties": {"note": _OPEN}}
    field = {
        "oneOf": [{"$ref": "#/components/schemas/Inner"}],
        "discriminator": {"propertyName": "kind"},
    }
    assert unlimited(_spec(field, Inner=inner)) == [
        "Inner.note: string needs maxLength"
    ]


def test_walker_fails_a_model_that_allows_extra_fields() -> None:
    inner = {"type": "object", "properties": {}, "additionalProperties": True}
    found = unlimited(_spec({"$ref": "#/components/schemas/Inner"}, Inner=inner))
    assert found == ["Inner: model allows extra fields"]


def test_walker_ends_on_a_recursive_ref() -> None:
    ref = {"$ref": "#/components/schemas/Tree"}
    tree = {"anyOf": [_OPEN, {"type": "array", "maxItems": 2, "items": ref}]}
    assert unlimited(_spec(ref, Tree=tree)) == ["Body.field: string needs maxLength"]


def test_walker_reports_a_body_without_a_schema() -> None:
    spec = {"paths": {"/x": {"post": {"requestBody": {"content": {"a/b": {}}}}}}}
    assert unlimited(spec) == ["post /x a/b: unknown request body without a schema"]


@pytest.mark.parametrize("mode", ["server", "local"])
def test_every_request_field_has_a_limit(mode: str, tmp_path: Path) -> None:
    found = unlimited(build_both_modes(tmp_path)[mode].openapi())
    assert not found, (
        "request fields without a size limit, take a type from "
        "pypsa_app/backend/schemas/limits.py:\n" + "\n".join(found)
    )
