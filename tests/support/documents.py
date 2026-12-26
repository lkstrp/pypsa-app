"""Document bodies shared by the document tests."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.schemas.charts import CompareChart, CompareQuery
from pypsa_app.backend.schemas.documents import (
    ChartBody,
    ReportBody,
    ReportDocumentResponse,
    TableBody,
)
from pypsa_app.backend.schemas.tables import StatisticsTable
from pypsa_app.backend.services.documents import service
from recordstats import StatisticsParams
from tests.support.users import editor_access

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project


def compare_body(facet: str | None = None) -> ChartBody:
    """A compare chart; a `facet` skips validation to reach the source's own check."""
    definition = CompareChart(
        source="compare",
        form="stacked",
        query=CompareQuery(metric="capex", by="carrier"),
        networks=["a.nc", "b.nc"],
    )
    if facet is not None:
        definition = definition.model_copy(update={"facet": facet})
    return ChartBody(definition=definition)


def table_body(metric: str = "capex", caption: str | None = None) -> TableBody:
    """A statistics table over one network."""
    definition = StatisticsTable(
        source="statistics",
        query=StatisticsParams(metric=metric),
        networks=["a.nc"],
    )
    return TableBody(definition=definition, caption=caption)


def add_item(db: Session, project: Project, kind: str, name: str = "item"):
    """A chart or table document made through the service."""
    body = compare_body() if kind == "chart" else table_body()
    return service.create(db, editor_access(project), kind, name, body)


def add_report(
    db: Session, project: Project, name: str = "rep", markdown: str = ""
) -> ReportDocumentResponse:
    """A report document made through the service, with `markdown` as its text."""
    response = service.create(
        db, editor_access(project), "report", name, ReportBody(markdown=markdown)
    )
    assert isinstance(response, ReportDocumentResponse)
    return response
