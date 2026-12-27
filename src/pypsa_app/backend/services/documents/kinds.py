"""The document kinds: each one's body, its empty body and its checks."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.documents import (
    REPORT_TEXT_MAX,
    ChartBody,
    MapSpec,
    ReportBody,
    TableBody,
)
from pypsa_app.backend.services.charts.registry import check_definition, title_of
from pypsa_app.backend.services.maps.layers import validate_spec
from pypsa_app.backend.services.tables.render import check_table, table_title

if TYPE_CHECKING:
    from collections.abc import Callable

    from pydantic import BaseModel

    from pypsa_app.backend.schemas.documents import DocumentKind

__all__ = ["KINDS", "NAME_MAX", "Kind", "name_after"]

NAME_MAX = 255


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


def _check_report(body: ReportBody) -> None:
    if len(body.markdown) > REPORT_TEXT_MAX:
        msg = (
            f"markdown must be 0 to {REPORT_TEXT_MAX} characters, "
            f"got {len(body.markdown)}"
        )
        raise UnprocessableError(msg)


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
        check=_check_report,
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


def name_after(
    kind: DocumentKind, name: str, before: BaseModel, after: BaseModel
) -> str:
    """Return the name a body change leaves: the derived one if the name followed it."""
    derive = KINDS[kind].derived_name
    if derive(before) == name and (new := derive(after)) is not None:
        return new
    return name
