"""Where reports show a chart or a table."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.models import Document
from pypsa_app.backend.schemas.address import Address
from pypsa_app.backend.schemas.directive import citations, table_citations
from pypsa_app.backend.schemas.documents import DocumentUse, ReportBody
from pypsa_app.backend.services import boards
from pypsa_app.backend.services.documents import responses, store

if TYPE_CHECKING:
    from collections.abc import Collection

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project

__all__ = ["report_uses"]


def _shows(
    db: Session,
    project: Project,
    cited: Address,
    document_id: uuid.UUID | None,
    places: Collection[str],
) -> bool:
    if cited.kind == "chart":
        return _is_document(cited, document_id)
    place = boards.place_of(db, project, cited)
    return place is not None and str(place) in places


def _is_document(cited: Address, document_id: uuid.UUID | None) -> bool:
    try:
        return uuid.UUID(cited.id) == document_id
    except ValueError:
        return False


def report_uses(
    db: Session,
    project: Project,
    document_id: uuid.UUID | None,
    places: Collection[str],
) -> list[DocumentUse]:
    """Return where each report's newest version shows the chart or table.

    A chart line shows it by citing the document `document_id` or one of the board
    `places`, and is a use of its own. The table lines citing `document_id` are one
    use per report, as they have no place.
    """
    reports = list(
        db.scalars(
            select(Document)
            .where(Document.project_id == project.id, Document.kind == "report")
            .order_by(Document.created_at, Document.id)
        )
    )
    newest = store.current(db, [r.id for r in reports])
    uses = []
    for report in reports:
        surface = responses.address_of("report", report.id)
        markdown = ReportBody.model_validate(newest[report.id].body).markdown
        for line in citations(markdown):
            if line.id is None or line.address is None:
                continue
            if not _shows(db, project, line.address, document_id, places):
                continue
            place = Address(surface=surface, section="charts", item=line.id)
            uses.append(
                DocumentUse(
                    holder="report",
                    address=str(place),
                    title=report.name,
                    pinned=line.address.version is not None,
                    session_id=None,
                )
            )
        tables = [a for a in table_citations(markdown) if _is_document(a, document_id)]
        if tables:
            uses.append(
                DocumentUse(
                    holder="report",
                    address=surface,
                    title=report.name,
                    pinned=all(a.version is not None for a in tables),
                    session_id=None,
                )
            )
    return uses
