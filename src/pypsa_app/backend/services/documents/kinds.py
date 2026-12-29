"""The document kinds: each one's body, its empty body and its checks."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.documents import (
    ChartBody,
    MapSpec,
    ReportBody,
    TableBody,
)
from pypsa_app.backend.schemas.limits import NAME_MAX
from pypsa_app.backend.services.charts.registry import check_definition, title_of
from pypsa_app.backend.services.maps.layers import validate_spec
from pypsa_app.backend.services.tables.render import check_table, table_title

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from pydantic import BaseModel

    from pypsa_app.backend.schemas.documents import DocumentKind

__all__ = ["KINDS", "NAME_MAX", "Kind", "checked_body", "name_after"]


@dataclass(frozen=True)
class Kind:
    """What a kind stores and refuses.

    `empty` builds the body of a fresh document, None when a kind has no blank
    one. `derived_name` is the name a body implies, None when it implies none.
    `slugged` kinds carry a project-unique slug.
    """

    body: type[BaseModel]
    empty: Callable[[], BaseModel] | None
    check: Callable[[Any], None]
    derived_name: Callable[[Any], str | None]
    slugged: bool = False


def _no_name(_body: object) -> str | None:
    return None


def _no_check(_body: object) -> None:
    """Pass a body whose model already holds every rule."""


def _check_chart(body: ChartBody) -> None:
    check_definition(body.definition)


def _chart_name(body: ChartBody) -> str:
    return title_of(body.definition)[:NAME_MAX]


def _check_table(body: TableBody) -> None:
    check_table(body.definition)


def _table_name(body: TableBody) -> str:
    return table_title(body.definition)[:NAME_MAX]


KINDS: dict[DocumentKind, Kind] = {
    "report": Kind(
        body=ReportBody,
        empty=ReportBody,
        check=_no_check,
        derived_name=_no_name,
        slugged=True,
    ),
    "map": Kind(
        body=MapSpec,
        empty=lambda: MapSpec(version=1),
        check=validate_spec,
        derived_name=_no_name,
    ),
    "chart": Kind(
        body=ChartBody,
        empty=None,
        check=_check_chart,
        derived_name=_chart_name,
    ),
    "table": Kind(
        body=TableBody,
        empty=None,
        check=_check_table,
        derived_name=_table_name,
    ),
}


def checked_body(kind: DocumentKind, body: BaseModel | Mapping[str, Any]) -> BaseModel:
    """Return ``body`` as the kind's model, after the kind's check.

    Build a body of new content with this, so a refusal is not a server error.
    """
    spec = KINDS[kind]
    if not isinstance(body, spec.body):
        try:
            body = spec.body.model_validate(body)
        except ValidationError as exc:
            error = exc.errors(include_url=False)[0]
            where = "".join(f"{part}: " for part in error["loc"][:1])
            msg = f"Invalid {kind} body: {where}{error['msg']}"
            raise UnprocessableError(msg) from exc
    spec.check(body)
    return body


def name_after(
    kind: DocumentKind, name: str, before: BaseModel, after: BaseModel
) -> str:
    """Return the name a body change leaves: the derived one if the name followed it."""
    derive = KINDS[kind].derived_name
    if derive(before) == name and (new := derive(after)) is not None:
        return new
    return name
