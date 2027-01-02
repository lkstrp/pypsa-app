"""Field metadata: the walk over the root and its domains, and the indexes on it.

Names are dotted, `<domain>.<field>`, except the root field `mode`.
"""

import types
import typing
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from types import MappingProxyType
from typing import Annotated, Any, Literal, cast

from pydantic import BaseModel, SecretStr, TypeAdapter, ValidationError
from pydantic.fields import FieldInfo

from pypsa_app.backend.settings.common import (
    EDITABLE_CLASSES,
    SCOPES,
    Editable,
    Scope,
    env_var,
    extra,
)
from pypsa_app.backend.settings.model import MODE_DEFAULTS, Settings

__all__ = [
    "CATEGORY_ORDER",
    "CREDENTIAL_ENDPOINTS",
    "DOMAINS",
    "FIELDS",
    "FIELD_EDITABLE",
    "FIELD_RESTRICTS",
    "FIELD_SCOPES",
    "FIELD_SECRETS",
    "Control",
    "FieldSpec",
    "env_var",
    "explicit",
    "field_category",
    "field_control",
    "field_default",
    "field_label",
    "field_nullable",
    "field_value",
    "field_value_problem",
    "flatten",
    "nest",
    "out_of_scope_fields",
    "value_of",
]

Control = Literal[
    "boolean", "integer", "number", "string", "enumeration", "list", "json", "secret"
]

# The settings page's category order is a contract, not the order the domains walk in.
CATEGORY_ORDER: tuple[str, ...] = (
    "Application",
    "File host",
    "Observability",
    "Database",
    "Authentication",
    "Networks",
    "Katalog",
    "Worker",
    "Runs",
    "Execution",
    "Agent",
    "Redis",
    "Rate limiting",
    "Email",
    "Sharing",
    "Billing",
)


@dataclass(frozen=True)
class FieldSpec:
    """One setting: where it lives and what its markers say."""

    name: str
    domain: str | None
    field: str
    info: FieldInfo
    scope: Scope
    editable: Editable
    category: str
    secret: bool
    restricts: bool
    env_var: str
    # The fields that say where a secret is sent, by dotted name.
    sent_to: tuple[str, ...]


def _spec(name: str, domain: str | None, field: str, info: FieldInfo) -> FieldSpec:
    marker = extra(info)
    scope = marker.get("scope")
    if scope not in SCOPES:
        msg = f"Settings.{name} has no valid scope marker, got {scope!r}"
        raise RuntimeError(msg)
    editable = marker.get("editable")
    if editable not in EDITABLE_CLASSES:
        msg = f"Settings.{name} has no valid editable marker, got {editable!r}"
        raise RuntimeError(msg)
    return FieldSpec(
        name=name,
        domain=domain,
        field=field,
        info=info,
        scope=scope,
        editable=editable,
        category=str(marker.get("category", "")),
        secret=marker.get("secret") is True,
        restricts=marker.get("restricts") is True,
        env_var=env_var(name),
        sent_to=tuple(cast("list[str]", marker.get("sent_to", []))),
    )


def _walk() -> tuple[dict[str, type[BaseModel]], dict[str, FieldSpec]]:
    domains: dict[str, type[BaseModel]] = {}
    fields: dict[str, FieldSpec] = {}
    for key, info in Settings.model_fields.items():
        if key == "mode":
            fields[key] = _spec(key, None, key, info)
            continue
        model = info.annotation
        if not (isinstance(model, type) and issubclass(model, BaseModel)):
            msg = f"Settings.{key} is a field outside a domain"
            raise TypeError(msg)
        domains[key] = model
    for domain, model in domains.items():
        for field, info in model.model_fields.items():
            name = f"{domain}.{field}"
            fields[name] = _spec(name, domain, field, info)
    return domains, fields


_DOMAINS, _FIELDS = _walk()
DOMAINS: Mapping[str, type[BaseModel]] = MappingProxyType(_DOMAINS)
FIELDS: Mapping[str, FieldSpec] = MappingProxyType(_FIELDS)

# Which modes may set each field, enforced by `validate_mode_matrix`.
FIELD_SCOPES: Mapping[str, Scope] = MappingProxyType(
    {n: s.scope for n, s in _FIELDS.items()}
)
FIELD_EDITABLE: Mapping[str, Editable] = MappingProxyType(
    {n: s.editable for n, s in _FIELDS.items()}
)
FIELD_SECRETS: frozenset[str] = frozenset(n for n, s in _FIELDS.items() if s.secret)

# Each credential's address fields, the only address it may be sent to. The bucket
# secret is not listed: it signs requests and is never sent. Server mode also refuses
# to run without it, so clearing it would refuse every edit of the endpoint alone.
CREDENTIAL_ENDPOINTS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {n: s.sent_to for n, s in _FIELDS.items() if s.sent_to}
)

# Who gets in, what they see, how often they may ask, whether they pay, which
# hosts a served page may reach, which paths stay out of the store and how long
# a finished run's token, a file link or a presigned bucket URL stays valid.
FIELD_RESTRICTS: frozenset[str] = frozenset(
    n for n, s in _FIELDS.items() if s.restricts
)

_ACRONYMS = {
    "llm": "LLM",
    "url": "URL",
    "cors": "CORS",
    "smtp": "SMTP",
    "api": "API",
    "id": "ID",
    "db": "DB",
    "mib": "MiB",
    "dsn": "DSN",
}


def _unwrapped(annotation: Any) -> Any:
    """Return the annotation with `Optional` and `Annotated` removed."""
    if typing.get_origin(annotation) in (typing.Union, types.UnionType):
        args = [a for a in typing.get_args(annotation) if a is not type(None)]
        if len(args) == 1:
            annotation = args[0]
    if typing.get_origin(annotation) is typing.Annotated:
        annotation = typing.get_args(annotation)[0]
    return annotation


def field_nullable(name: str) -> bool:
    """Whether the field's type admits `None`."""
    return type(None) in typing.get_args(FIELDS[name].info.annotation)


_SCALAR_CONTROLS: dict[Any, Control] = {
    bool: "boolean",
    int: "integer",
    float: "number",
    SecretStr: "secret",
    dict: "json",
    list: "json",
}


def field_control(name: str) -> tuple[Control, tuple[str, ...] | None]:
    """Return the control type for the field, plus the options of an enumeration."""
    spec = FIELDS[name]
    if spec.secret:
        return "secret", None
    annotation = _unwrapped(spec.info.annotation)
    if typing.get_origin(annotation) is Literal:
        return "enumeration", tuple(str(v) for v in typing.get_args(annotation))
    if annotation is str:
        return ("list" if extra(spec.info).get("control") == "list" else "string"), None
    control = _SCALAR_CONTROLS.get(typing.get_origin(annotation) or annotation)
    if control is None:
        msg = f"Settings.{name} has an annotation with no control: {annotation!r}"
        raise RuntimeError(msg)
    return control, None


def field_category(name: str) -> str:
    """Return the category the field is grouped under."""
    return FIELDS[name].category


def field_label(name: str) -> str:
    """Return the `label` marker, else sentence case of the field name.

    Acronyms uppercased.
    """
    label = extra(FIELDS[name].info).get("label")
    if label:
        return str(label)
    field = FIELDS[name].field
    words = [_ACRONYMS.get(w, w) for w in field.split("_")]
    first = words[0]
    if first == field.split("_", maxsplit=1)[0]:
        words[0] = first.capitalize()
    return " ".join(words)


def field_default(name: str, mode: str) -> Any:
    """Return the field's default under this mode, so per-mode defaults resolve."""
    per_mode = MODE_DEFAULTS.get(name)
    if per_mode is not None:
        return per_mode[typing.cast("Literal['local', 'server']", mode)]
    return FIELDS[name].info.get_default(call_default_factory=True)


@cache
def _adapter(name: str) -> TypeAdapter[Any]:
    info = FIELDS[name].info
    return TypeAdapter(Annotated[info.annotation, info])  # ty: ignore[invalid-type-form]


def field_value(name: str, value: Any) -> Any:
    """Return the value converted to the field's own type, or raise `ValidationError`.

    Model validators across fields do not run.
    """
    return _adapter(name).validate_python(value)


def field_value_problem(name: str, value: Any) -> str | None:
    """Why the value fails the field's own type and bounds, None when it passes.

    Checks the field alone: model validators across fields do not run.
    """
    try:
        field_value(name, value)
    except ValidationError as exc:
        return exc.errors()[0]["msg"]
    return None


def out_of_scope_fields(mode: Literal["local", "server"]) -> frozenset[str]:
    """Fields that must not be set explicitly under this mode."""
    return frozenset(
        name for name, scope in FIELD_SCOPES.items() if scope not in ("both", mode)
    )


def value_of(instance: Settings, name: str) -> Any:
    """Return the instance's value of a dotted field."""
    spec = FIELDS[name]
    holder = instance if spec.domain is None else getattr(instance, spec.domain)
    return getattr(holder, spec.field)


def explicit(instance: Settings) -> dict[str, Any]:
    """Return the fields the instance had set explicitly, by dotted name."""
    out: dict[str, Any] = {}
    if "mode" in instance.model_fields_set:
        out["mode"] = instance.mode
    for domain in DOMAINS:
        sub = getattr(instance, domain)
        out |= {f"{domain}.{f}": getattr(sub, f) for f in sub.model_fields_set}
    return out


def nest(flat: Mapping[str, Any]) -> dict[str, Any]:
    """Dotted names to the nested kwargs `Settings` takes."""
    out: dict[str, Any] = {}
    for name, value in flat.items():
        domain, dot, field = name.partition(".")
        if dot:
            out.setdefault(domain, {})[field] = value
        else:
            out[domain] = value
    return out


def flatten(values: Mapping[str, Any]) -> dict[str, Any]:
    """Nested kwargs (`mode=` and `<domain>={field: value}`) to dotted names.

    An unknown domain or field raises `KeyError` naming it.
    """
    flat: dict[str, Any] = {}
    for key, value in values.items():
        if key == "mode":
            flat[key] = value
        elif key not in DOMAINS:
            raise KeyError(key)
        else:
            for field, item in value.items():
                name = f"{key}.{field}"
                if name not in FIELDS:
                    raise KeyError(name)
                flat[name] = item
    return flat
