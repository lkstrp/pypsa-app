"""The chart reference: what a chart definition accepts, read off the schemas.

One section per chart source (`CHART_VARIANTS`): its forms, the fields of its
`query` and the fields a definition of it takes beside the query, then the
`style` knobs and the paths an `echarts` patch may set. Everything is read from
the Pydantic models and the patch allowlist, so the text says what the app
accepts. The assistant reads one section at a time through `chart_reference`.
"""

import json
from pathlib import Path
from typing import Any

from pypsa_app.backend.schemas import chart_style
from pypsa_app.backend.schemas.chart_style import ChartStyle
from pypsa_app.backend.schemas.charts import CHART_VARIANTS, ChartVariant

ALLOWLIST = Path(chart_style.__file__).with_name("echarts_allowlist.json")

# Definition fields with a section of their own, or none.
_OWN_SECTION = ("source", "form", "query", "style", "echarts")
# Fields the schemas leave without a description.
_PLAIN = {
    "networks": "The networks to draw.",
    "files": "The run files to draw, by their path in the run's workdir.",
}
# What a form's rule flags let a definition add.
_FLAGS = {
    "needs_time": "needs a time axis",
    "facets": "`facet`",
    "marks": "`marks`",
    "lines": "`style.lines`",
    "layout": "`style.layout`",
}

STYLE_INTRO = (
    "The typed knobs every chart takes under `style`. A knob a form cannot draw is "
    "refused."
)
PATCH_INTRO = (
    "For what `style` cannot say: a small ECharts option merged over the drawn chart. "
    "Only the paths below are accepted. A `series` entry is matched by its `name`, "
    "which must be one the chart draws (the lint's `series_names`); axes are matched "
    "by position."
)


def _resolve(schema: dict[str, Any], defs: dict[str, Any]) -> dict[str, Any]:
    ref = schema.get("$ref")
    if ref is None:
        return schema
    return {
        **defs[ref.rsplit("/", 1)[-1]],
        **{k: v for k, v in schema.items() if k != "$ref"},
    }


def _type(schema: dict[str, Any], defs: dict[str, Any]) -> str:  # noqa: PLR0911 one return per JSON schema shape
    """Return a JSON schema as a short type.

    `text`, `number`, `list of text`, the allowed values of an enum, the name of
    a nested object.
    """
    schema = _resolve(schema, defs)
    if "const" in schema:
        return f"`{json.dumps(schema['const'])}`"
    if "enum" in schema:
        return ", ".join(f"`{value}`" for value in schema["enum"])
    options = schema.get("anyOf") or schema.get("oneOf")
    if options:
        kinds = [_type(o, defs) for o in options if o.get("type") != "null"]
        return " or ".join(dict.fromkeys(kinds))
    kind = schema.get("type")
    if kind == "array":
        if "prefixItems" in schema:
            inner = ", ".join(_type(item, defs) for item in schema["prefixItems"])
            return f"[{inner}]"
        return f"list of {_type(schema.get('items', {}), defs)}"
    if kind == "object":
        if "properties" in schema:
            return "object"
        extra = schema.get("additionalProperties")
        return f"map of {_type(extra, defs)}" if isinstance(extra, dict) else "object"
    names = {"string": "text", "integer": "whole number", "boolean": "true/false"}
    return names.get(kind, kind or "any")


def _bounds(schema: dict[str, Any]) -> str:
    if "prefixItems" in schema:
        return ""
    low = schema.get("minimum", schema.get("exclusiveMinimum", schema.get("minItems")))
    high = schema.get("maximum", schema.get("exclusiveMaximum", schema.get("maxItems")))
    if low is not None and low == high:
        return f" (exactly {low})"
    if low is not None and high is not None:
        return f" ({low} to {high})"
    if low is not None:
        return f" (from {low})"
    if high is not None:
        return f" (up to {high})"
    return ""


def _nested(schema: dict[str, Any], defs: dict[str, Any]) -> dict[str, Any] | None:
    """Return the object schema a field holds, directly, optionally or as list items."""
    schema = _resolve(schema, defs)
    if schema.get("type") == "object" and "properties" in schema:
        return schema
    if schema.get("type") == "array" and isinstance(schema.get("items"), dict):
        return _nested(schema["items"], defs)
    for option in schema.get("anyOf") or schema.get("oneOf") or []:
        found = _nested(option, defs)
        if found is not None:
            return found
    return None


def _cell(text: str) -> str:
    return " ".join(text.split()).replace("|", "\\|")


def _default(schema: dict[str, Any], *, required: bool) -> str:
    if required:
        return "required"
    value = schema.get("default")
    if value is None or value in ({}, []):
        return ""
    return f"`{json.dumps(value)}`"


def _rows(
    schema: dict[str, Any],
    defs: dict[str, Any],
    prefix: str = "",
    skip: tuple[str, ...] = (),
) -> list[str]:
    """One table row per field, a nested object's fields under dotted names."""
    required = set(schema.get("required", []))
    rows: list[str] = []
    for name, raw in schema.get("properties", {}).items():
        if name in skip:
            continue
        field = _resolve(raw, defs)
        inner = _nested(raw, defs)
        bounds = "".join(
            _bounds(o)
            for o in [field, *(field.get("anyOf") or [])]
            if isinstance(o, dict)
        )
        rows.append(
            f"| `{prefix}{name}` | {_cell(_type(raw, defs))}{bounds} "
            f"| {_default(field, required=name in required)} "
            f"| {_cell(raw.get('description') or _PLAIN.get(prefix + name, ''))} |"
        )
        if inner is not None:
            rows.extend(_rows(inner, defs, f"{prefix}{name}."))
    return rows


def _table(rows: list[str]) -> list[str]:
    return ["| Field | Accepts | Default | What it does |", "|---|---|---|---|", *rows]


def _forms(variant: ChartVariant) -> list[str]:
    default = variant.model_fields["form"].default
    lines = ["| Form | What it draws | Also takes |", "|---|---|---|"]
    for name, rule in variant.FORMS.items():
        flags = [text for flag, text in _FLAGS.items() if getattr(rule, flag)]
        mark = " (default)" if name == default and len(variant.FORMS) > 1 else ""
        lines.append(
            f"| `{name}`{mark} | {_cell(rule.description)} | {', '.join(flags)} |"
        )
    return lines


def _source(variant: ChartVariant) -> list[str]:
    schema = variant.model_json_schema()
    defs = schema.get("$defs", {})
    name = schema["properties"]["source"]["const"]
    query = _resolve(schema["properties"]["query"], defs)
    lines = [f"## {name}", "", variant.DESCRIPTION, "", *_forms(variant), ""]
    rows = _rows(query, defs)
    lines += ["### query", "", *(_table(rows) if rows else ["No fields."]), ""]
    lines += [
        "### beside the query",
        "",
        *_table(_rows(schema, defs, skip=_OWN_SECTION)),
        "",
    ]
    return lines


def _style() -> list[str]:
    schema = ChartStyle.model_json_schema()
    return [
        "## style",
        "",
        STYLE_INTRO,
        "",
        *_table(_rows(schema, schema.get("$defs", {}))),
        "",
    ]


def _patch() -> list[str]:
    allow = json.loads(ALLOWLIST.read_text(encoding="utf-8"))
    lines = [
        "## echarts patch",
        "",
        PATCH_INTRO,
        "",
        "| Path | Accepts |",
        "|---|---|",
    ]
    for path, kind in allow["paths"].items():
        accepts = (
            ", ".join(f"`{value}`" for value in kind["enum"])
            if isinstance(kind, dict)
            else kind
        )
        lines.append(f"| `{path}` | {accepts} |")
    refused = ", ".join(f"`{root}`" for root in allow["refused_roots"])
    lines += [
        "",
        f"Refused outright: {refused}, and anything over {allow['max_bytes']} bytes.",
        "",
    ]
    return lines


def source_names() -> tuple[str, ...]:
    """Return the chart sources, in the order the reference lists them."""
    return tuple(
        v.model_json_schema()["properties"]["source"]["const"] for v in CHART_VARIANTS
    )


def source_section(source: str) -> str:
    """Return one source's section: its forms, its query and its other fields.

    Raises `KeyError` for a name that is no chart source.
    """
    variant = dict(zip(source_names(), CHART_VARIANTS, strict=True))[source]
    return "\n".join(_source(variant)).rstrip("\n")


def style_section() -> str:
    """Return the section of the `style` knobs."""
    return "\n".join(_style()).rstrip("\n")


def patch_section() -> str:
    """Return the section of the paths an `echarts` patch may set."""
    return "\n".join(_patch()).rstrip("\n")
