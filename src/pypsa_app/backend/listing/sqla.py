"""Translate a FilterAst into a SQLAlchemy boolean expression."""

from __future__ import annotations

import enum
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from pydantic import ValidationError
from sqlalchemy import and_, false, func, not_, or_, select, true

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.listing.ast import (
    AndNode,
    FilterAst,
    FilterAstAdapter,
    InNode,
    NotNode,
    OrNode,
    TextNode,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from sqlalchemy import ColumnElement, Select
    from sqlalchemy.orm import InstrumentedAttribute, Session


@dataclass(frozen=True)
class FieldSpec:
    """Maps a filter field name to its SQL column and string-to-type coercer.

    The coercer takes all values of one node at once, so it can resolve them in
    one query.

    A column, or any expression over one, so a facet can stand for something
    the schema computes rather than stores.
    """

    column: InstrumentedAttribute[Any] | ColumnElement[Any]
    coerce: Callable[[Sequence[str]], list[Any]]


FieldMap = dict[str, FieldSpec]

_MAX_NODES = 50
_MAX_VALUES = 100


class _HasId(Protocol):
    """A model with an `id` column, the shape name_to_id resolves to."""

    id: Any


def each(coerce_one: Callable[[str], Any]) -> Callable[[Sequence[str]], list[Any]]:
    """Lift a per-value coercer to a FieldSpec coercer."""

    def coerce(values: Sequence[str]) -> list[Any]:
        return [coerce_one(v) for v in values]

    return coerce


def enum_coercer[E: enum.Enum](cls: type[E]) -> Callable[[str], E]:
    """Return a case-insensitive string-to-enum coercer."""

    def coerce(s: str) -> E:
        target = s.casefold()
        for member in cls:
            if str(member.value).casefold() == target:
                return member
        msg = f"{s!r} is not a valid {cls.__name__}"
        raise ValueError(msg)

    return coerce


def project_coercer(s: str) -> uuid.UUID:
    """Coerce a project facet value.

    Every project-bearing resource filterable on this facet now requires a
    project, so there is no unassigned literal to special-case.
    """
    return uuid.UUID(s)


def name_to_id[M: _HasId](
    db: Session, model: type[M], name_attr: str, label: str
) -> Callable[[Sequence[str]], list[Any]]:
    """Return a coercer that resolves `model.<name_attr>` values to their `id`."""

    def coerce(values: Sequence[str]) -> list[Any]:
        name = getattr(model, name_attr)
        rows = db.execute(select(name, model.id).where(name.in_(values)))
        ids = dict(rows.tuples().all())
        for value in values:
            if value not in ids:
                msg = f"Unknown {label}: {value}"
                raise ValueError(msg)
        return [ids[v] for v in values]

    return coerce


def _in_to_sqla(ast: InNode, field_map: FieldMap) -> ColumnElement[bool]:
    """Translate an InNode to a SQL IN clause. Empty values return FALSE."""
    spec = field_map.get(ast.field)
    if spec is None:
        msg = f"Unknown filter field: {ast.field!r}"
        raise UnprocessableError(msg)
    values = list(dict.fromkeys(ast.values))
    if not values:
        return false()
    try:
        coerced = spec.coerce(values)
    except ValueError as e:
        msg = f"Invalid value for filter {ast.field!r}: {e}"
        raise UnprocessableError(msg) from None
    # A None coerces to "unassigned", and IN (NULL) never matches, so it has to
    # become an IS NULL sitting beside the IN of the remaining values.
    rest = [v for v in coerced if v is not None]
    if len(rest) == len(coerced):
        return spec.column.in_(rest)
    if not rest:
        return spec.column.is_(None)
    return or_(spec.column.is_(None), spec.column.in_(rest))


def _escape_like(value: str) -> str:
    r"""Escape SQL LIKE wildcards. Backslash is the escape char (set in `escape=`)."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _text_to_sqla(
    ast: TextNode,
    text_fields: tuple[InstrumentedAttribute[Any], ...],
) -> ColumnElement[bool]:
    """Translate a TextNode to ILIKE across all text_fields, OR-joined."""
    if not text_fields:
        msg = "text search not supported here"
        raise UnprocessableError(msg)
    pattern = f"%{_escape_like(ast.value)}%"
    return or_(*(f.ilike(pattern, escape="\\") for f in text_fields))


def to_sqla(
    ast: FilterAst,
    field_map: FieldMap,
    text_fields: tuple[InstrumentedAttribute[Any], ...] = (),
) -> ColumnElement[bool]:
    """Recursively translate a FilterAst into a SQLAlchemy boolean expression.

    Empty AND = TRUE, empty OR = FALSE. Pass text_fields to enable
    free-text search. Empty tuple rejects TextNode leaves.
    """
    if isinstance(ast, InNode):
        return _in_to_sqla(ast, field_map)
    if isinstance(ast, TextNode):
        return _text_to_sqla(ast, text_fields)
    if isinstance(ast, AndNode):
        return (
            and_(*(to_sqla(c, field_map, text_fields) for c in ast.children))
            if ast.children
            else true()
        )
    if isinstance(ast, OrNode):
        return (
            or_(*(to_sqla(c, field_map, text_fields) for c in ast.children))
            if ast.children
            else false()
        )
    if isinstance(ast, NotNode):
        # SQL NOT of unknown stays unknown, so rows with an empty field would
        # drop out of a negated filter. Read unknown as false before negating.
        child = to_sqla(ast.child, field_map, text_fields)
        return not_(func.coalesce(child, false()))
    msg = f"Unknown AST node type: {type(ast).__name__}"
    raise UnprocessableError(msg)


def _refuse_oversized(ast: FilterAst) -> None:
    """Refuse a tree with too many nodes, or too many values in one node."""
    pending = [ast]
    count = 0
    while pending:
        node = pending.pop()
        count += 1
        if count > _MAX_NODES:
            msg = f"A filter holds at most {_MAX_NODES} conditions"
            raise UnprocessableError(msg)
        if isinstance(node, AndNode | OrNode):
            pending.extend(node.children)
        elif isinstance(node, NotNode):
            pending.append(node.child)
        elif isinstance(node, InNode) and len(node.values) > _MAX_VALUES:
            msg = f"A filter condition holds at most {_MAX_VALUES} values"
            raise UnprocessableError(msg)


def resolve_filter_ast(filter_q: str | None) -> FilterAst:
    """Parse a JSON filter string into a FilterAst. None means no filter."""
    if filter_q is None:
        return AndNode(children=[])
    try:
        ast = FilterAstAdapter.validate_json(filter_q)
    except ValidationError as e:
        msg = f"Invalid filter_q: {e}"
        raise UnprocessableError(msg) from None
    _refuse_oversized(ast)
    return ast


def apply_filter_to_query(
    query: Select[Any],
    filter_q: str | None,
    field_map: FieldMap,
    text_fields: tuple[InstrumentedAttribute[Any], ...] = (),
) -> Select[Any]:
    """Parse and apply a JSON filter to a query. Raises a 422 on bad input."""
    ast = resolve_filter_ast(filter_q)
    return query.filter(to_sqla(ast, field_map, text_fields))
