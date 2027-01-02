r"""The report directive grammar: attributes, leaf lines and inline refs.

One attribute syntax, `key="v"` (also `'v'` or a bare word), backs the leaf line
`::name{...}` (`::chart{...}`) and the inline entity ref `:run{id="..."}`. Quoted
values backslash-escape the quote, `\` and newline (`\n`).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pydantic import TypeAdapter, ValidationError

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.schemas.address import Address
from pypsa_app.backend.schemas.charts import ChartDefinition

if TYPE_CHECKING:
    from collections.abc import Mapping
    from uuid import UUID

__all__ = [
    "ENTITY_REF_KINDS",
    "Citation",
    "EntityRef",
    "ParsedLeaf",
    "chart_directive",
    "citations",
    "cite_directive",
    "cited_address",
    "definition_from_attrs",
    "definition_payload",
    "directive_networks",
    "entity_ref",
    "format_attrs",
    "frame_attrs",
    "leaf_line",
    "network_ref",
    "parse_attrs",
    "parse_chart_directives",
    "parse_entity_ref_offsets",
    "parse_leaf_lines",
    "recite",
    "report_ref",
    "run_ref",
    "set_directive_id",
    "table_citations",
]

# The lookbehind keeps a long word from being retried at each of its letters.
_ATTR_RE = re.compile(
    r"""(?<![\w-])([A-Za-z_][\w-]*)=(?:"((?:\\.|[^"\\])*)"|'((?:\\.|[^'\\])*)'|(\S*))"""
)
_UNESCAPE_RE = re.compile(r"\\(.)")


def _unescape(raw: str) -> str:
    return _UNESCAPE_RE.sub(lambda m: "\n" if m.group(1) == "n" else m.group(1), raw)


def _quote(value: str) -> str:
    """Single quotes when the value holds a `"`, double quotes otherwise."""
    quote = "'" if '"' in value else '"'
    escaped = value.replace("\\", "\\\\").replace("\n", "\\n")
    escaped = escaped.replace(quote, "\\" + quote)
    return f"{quote}{escaped}{quote}"


def parse_attrs(src: str) -> dict[str, str]:
    """Return the `key=value` pairs of `src`, values unescaped (last repeat wins)."""
    attrs: dict[str, str] = {}
    for m in _ATTR_RE.finditer(src):
        double, single, bare = m.group(2), m.group(3), m.group(4)
        if double is not None:
            attrs[m.group(1)] = _unescape(double)
        elif single is not None:
            attrs[m.group(1)] = _unescape(single)
        else:
            attrs[m.group(1)] = bare
    return attrs


def format_attrs(attrs: Mapping[str, str]) -> str:
    """Space-separated `key="value"` pairs, quoted and escaped."""
    return " ".join(f"{k}={_quote(v)}" for k, v in attrs.items())


# Leaf lines


def leaf_line(name: str, attrs: Mapping[str, str]) -> str:
    """`::name{...}`, or bare `::name` without attrs."""
    if not attrs:
        return f"::{name}"
    return f"::{name}{{{format_attrs(attrs)}}}"


@dataclass(frozen=True)
class ParsedLeaf:
    """One leaf line: its offset in the body and its decoded attrs."""

    offset: int
    attrs: dict[str, str]


# A backtick fence takes no backtick after it, else the line is inline code.
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}(?=[^`\n]*$)|~{3,})(.*)$", re.MULTILINE)


def fenced_spans(body: str) -> list[range]:
    """Return the offsets each code fence covers, an unclosed one to the end."""
    spans: list[range] = []
    opening: re.Match[str] | None = None
    for m in _FENCE_RE.finditer(body):
        if opening is None:
            opening = m
        elif m[1].startswith(opening[1]) and not m[2].strip():
            spans.append(range(opening.start(), m.end()))
            opening = None
    if opening is not None:
        spans.append(range(opening.start(), len(body)))
    return spans


def parse_leaf_lines(body: str, name: str) -> list[ParsedLeaf]:
    """Each line-anchored `::name{...}` (or bare `::name`) of `body`, in order.

    Anchoring on the line start also finds leaves inside a `:::row` block,
    whose children sit on lines of their own. Lines in a code fence are text.
    """
    line_re = re.compile(
        rf"^::{re.escape(name)}(?:\{{(.*)\}})?[ \t]*\r?$", re.MULTILINE
    )
    # Spans and lines both come in document order, so one pass over each is enough.
    spans = iter(fenced_spans(body))
    span = next(spans, range(0))
    leaves = []
    for m in line_re.finditer(body):
        while span and span.stop <= m.start():
            span = next(spans, range(0))
        if m.start() not in span:
            attrs = parse_attrs(m.group(1) or "")
            leaves.append(ParsedLeaf(offset=m.start(), attrs=attrs))
    return leaves


# Inline entity refs

ENTITY_REF_KINDS: frozenset[str] = frozenset({"run", "network", "report"})
EntityRef = tuple[str, str]  # (kind, id) as written

# An unquoted `{`, or a backslash before a quote, would let every unclosed opener
# rescan the rest of the line.
_REF_BODY = (
    r"""(?:"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'"""
    r"""|[^{}"'\\\n]|\\(?!["']))*"""
)
_ENTITY_REF_RE = re.compile(
    r":(" + "|".join(sorted(ENTITY_REF_KINDS)) + r")\{(" + _REF_BODY + r")\}"
)


def entity_ref(kind: str, ref_id: str) -> str:
    return f":{kind}{{{format_attrs({'id': ref_id})}}}"


def run_ref(run_id: UUID) -> str:
    return entity_ref("run", str(run_id))


def network_ref(path: str) -> str:
    return entity_ref("network", path)


def report_ref(report_id: UUID) -> str:
    return entity_ref("report", str(report_id))


def parse_entity_ref_offsets(text: str) -> list[tuple[int, EntityRef]]:
    """Offset and (kind, id) of each entity ref in text, in order.

    Duplicates are kept. A match without a non-empty `id` stays literal.
    """
    found: list[tuple[int, EntityRef]] = []
    for m in _ENTITY_REF_RE.finditer(text):
        ref_id = parse_attrs(m[2]).get("id")
        if ref_id:
            found.append((m.start(), (m[1], ref_id)))
    return found


# Chart directive

# A new top-level definition field also goes into `chart_directive` and
# `definition_from_attrs` here and `CHART_ATTRS` in `features/charts/attrs.ts`;
# `test_directive_fixtures.py` only covers the cases in `directives.json`.
_FRAME_ATTRS = ("title", "subtitle", "caption", "credit", "width")


def _json(value: object) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def definition_payload(definition: ChartDefinition) -> dict[str, Any]:
    """`definition` dumped with `query`, `marks` and `style` as set."""
    payload = definition.model_dump(mode="json")
    for name in ("query", "marks", "style"):
        value = getattr(definition, name, None)
        if value is not None and name in payload:
            payload[name] = value.model_dump(mode="json", exclude_unset=True)
    return payload


def chart_directive(
    definition: ChartDefinition, frame: Mapping[str, str] | None = None
) -> str:
    """Return the canonical directive line that draws `definition` in a report.

    A directive carries the whole definition, so a report needs no stored chart.
    `networks` (`files` on a file-bound variant), `query`, `marks`, `style` and
    `echarts` are compact JSON, quoted so a path holding `}`, `,` or a quote
    survives the round trip.
    """
    attrs: dict[str, str] = {
        "source": definition.source,
        "form": definition.form,
    }
    files = getattr(definition, "files", None)
    if files:
        attrs["files"] = _json(files)
    else:
        attrs["networks"] = _json(getattr(definition, "networks", []))
    payload = definition_payload(definition)
    query = payload["query"]
    if query:
        attrs["query"] = _json(query)
    facet = getattr(definition, "facet", None)
    if facet:
        attrs["facet"] = facet
    fold = getattr(definition, "fold", None)
    if fold:
        attrs["fold"] = str(fold)
    if payload.get("marks") is not None:
        attrs["marks"] = _json(payload["marks"])
    for name in ("style", "echarts"):
        if payload.get(name):
            attrs[name] = _json(payload[name])
    for name in _FRAME_ATTRS:
        value = (frame or {}).get(name)
        if value:
            attrs[name] = value
    return leaf_line("chart", attrs)


def parse_chart_directives(body: str) -> list[ParsedLeaf]:
    """Each line-anchored `::chart{...}` directive of `body`, in order."""
    return parse_leaf_lines(body, "chart")


def cite_directive(
    address: str,
    directive_id: str | None = None,
    frame: Mapping[str, str] | None = None,
) -> str:
    """Return the canonical directive line that cites the chart at `address`."""
    attrs = {"address": address}
    if directive_id:
        attrs["id"] = directive_id
    attrs.update(frame_attrs(frame or {}))
    return leaf_line("chart", attrs)


def cited_address(attrs: Mapping[str, str]) -> Address | None:
    """Return the address a directive cites, None without a usable one."""
    if "address" not in attrs:
        return None
    try:
        return Address.parse(attrs["address"])
    except UnprocessableError:
        return None


@dataclass(frozen=True)
class Citation:
    """One `::chart` line of a report.

    `line` counts from 1. `address` is None on an inline definition and on an address
    that does not parse.
    """

    id: str | None
    address: Address | None
    line: int
    attrs: dict[str, str]


def citations(markdown: str) -> list[Citation]:
    """Each `::chart` directive of `markdown`, in order."""
    return [
        Citation(
            id=leaf.attrs.get("id"),
            address=cited_address(leaf.attrs),
            line=markdown.count("\n", 0, leaf.offset) + 1,
            attrs=leaf.attrs,
        )
        for leaf in parse_chart_directives(markdown)
    ]


def table_citations(markdown: str) -> list[Address]:
    """Return what the `::table` directives of `markdown` cite, in order.

    A line without the address of a table is text.
    """
    cited = (cited_address(x.attrs) for x in parse_leaf_lines(markdown, "table"))
    return [a for a in cited if a and a.kind == "table"]


def recite(
    markdown: str,
    directive_id: str,
    address: str | None,
    *,
    frame: Mapping[str, str] | None = None,
    recaption: bool = False,
) -> str:
    """Return `markdown` with the chart `directive_id` citing `address` instead.

    Without an `address` it cites what it did. Its frame attrs stay, except for the
    caption with `recaption`, and `frame` adds those it does not set. `NotFoundError`
    when no chart line has the id.
    """
    found = next((c for c in citations(markdown) if c.id == directive_id), None)
    if found is None:
        msg = f"No chart {directive_id!r} in this report."
        raise NotFoundError(msg)
    lines = markdown.split("\n")
    ending = "\r" if lines[found.line - 1].endswith("\r") else ""
    own = frame_attrs(found.attrs)
    if recaption:
        own.pop("caption", None)
    attrs = {**(frame or {}), **own}
    cited = address or found.attrs["address"]
    lines[found.line - 1] = cite_directive(cited, directive_id, attrs) + ending
    return "\n".join(lines)


def set_directive_id(line: str, directive_id: str) -> str:
    """Return a `::chart` line with `directive_id` as its only `id`.

    The other attrs stay as written. The id follows a quoted `address`, else leads,
    where an unterminated quote further right cannot swallow it.
    """
    kept = line.rstrip(" \t\r")
    inner = kept.removeprefix("::chart").removeprefix("{").removesuffix("}")
    for m in reversed(list(_ATTR_RE.finditer(inner))):
        if m[1] == "id":
            inner = inner[: m.start()].rstrip() + inner[m.end() :]
    inner = inner.strip()
    address = next(
        (m for m in _ATTR_RE.finditer(inner) if m[1] == "address" and m[4] is None),
        None,
    )
    at = address.end() if address else 0
    parts = (inner[:at], format_attrs({"id": directive_id}), inner[at:].lstrip())
    return f"::chart{{{' '.join(p for p in parts if p)}}}{line[len(kept) :]}"


def directive_networks(attrs: Mapping[str, str]) -> list[str]:
    """Return the network paths a directive names.

    `[]` for missing or malformed JSON.
    """
    try:
        value = json.loads(attrs.get("networks", ""))
    except (ValueError, RecursionError):
        return []
    if not isinstance(value, list) or not all(isinstance(p, str) for p in value):
        return []
    return list(value)


_DEFINITION_ADAPTER: TypeAdapter[ChartDefinition] = TypeAdapter(ChartDefinition)


def _json_attr(attrs: Mapping[str, str], name: str) -> Any:
    try:
        return json.loads(attrs[name])
    except (ValueError, RecursionError) as e:
        msg = f"chart attribute {name} is not valid JSON: {e}"
        raise UnprocessableError(msg) from e


def frame_attrs(attrs: Mapping[str, str]) -> dict[str, str]:
    """Return the frame attrs a `::chart` directive sets."""
    return {n: attrs[n] for n in _FRAME_ATTRS if attrs.get(n)}


def definition_from_attrs(
    attrs: Mapping[str, str],
) -> tuple[ChartDefinition, dict[str, str]]:
    """Return the definition a `::chart` directive carries and its frame attrs.

    The inverse of `chart_directive`. Malformed JSON or an invalid definition
    raises `UnprocessableError` naming the attribute or field.
    """
    raw: dict[str, Any] = {}
    for name in ("source", "form", "facet"):
        if name in attrs:
            raw[name] = attrs[name]
    for name in ("networks", "files", "query", "marks", "style", "echarts"):
        if name in attrs:
            raw[name] = _json_attr(attrs, name)
    if "fold" in attrs:
        try:
            raw["fold"] = int(attrs["fold"])
        except ValueError as e:
            msg = f"chart attribute fold is not an integer: {attrs['fold']!r}"
            raise UnprocessableError(msg) from e
    try:
        definition = _DEFINITION_ADAPTER.validate_python(raw)
    except ValidationError as err:
        detail = "; ".join(
            f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in err.errors()
        )
        msg = f"invalid chart definition: {detail}"
        raise UnprocessableError(msg) from err
    return definition, frame_attrs(attrs)
