"""Resolve an address to the chart it shows."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.models import ProjectRole
from pypsa_app.backend.schemas.address import Address
from pypsa_app.backend.schemas.directive import (
    definition_from_attrs,
    frame_attrs,
    parse_chart_directives,
)
from pypsa_app.backend.schemas.documents import (
    ChartBody,
    ChartDocumentResponse,
    ReportDocumentResponse,
)
from pypsa_app.backend.schemas.pointers import ResolvedChart
from pypsa_app.backend.services import boards
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.charts.registry import title_of
from pypsa_app.backend.services.documents import service as documents
from pypsa_app.backend.services.documents import store
from pypsa_app.backend.services.documents.kinds import name_after

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.documents import DocumentResponse
    from pypsa_app.backend.services.access.policy import Access

__all__ = ["resolve_chart"]

_FORMS = (
    "chart:<id>[@<version>], network:<path>#results/<item>, "
    "inputs:<folder>#inputs/<item>, run:<id>#inputs/<item>, "
    "run:<id>#compare/<item>, file:<path>#figure/<item> or "
    "report:<id>#charts/<directive id>"
)


def resolve_chart(
    db: Session, access: Access, address: Address | str, *, draw_hidden: bool = False
) -> ResolvedChart:
    """Return the chart `address` shows.

    `draw_hidden` also returns a figure hidden on its board.
    """
    require(access, ProjectRole.VIEWER)
    if isinstance(address, str):
        address = Address.parse(address)
    if address.kind == "report" and address.section is not None:
        return _report_chart(db, access, address, draw_hidden=draw_hidden)
    return _cited_chart(db, access, address, draw_hidden=draw_hidden)


def _cited_chart(
    db: Session, access: Access, address: Address, *, draw_hidden: bool
) -> ResolvedChart:
    """Return the chart of an address a report directive can cite."""
    if address.kind == "chart":
        return _document_chart(db, access, address)
    if address.kind in boards.BOARD_SECTIONS and address.item is not None:
        return _board_chart(db, access, address, draw_hidden=draw_hidden)
    msg = f"Address {str(address)!r} names no chart; a chart address reads {_FORMS}."
    raise UnprocessableError(msg)


def _read(db: Session, access: Access, address: Address) -> DocumentResponse:
    """`documents.resolve`, saying of a missing document id that it was deleted."""
    try:
        document_id = uuid.UUID(address.id)
    except ValueError:
        pass  # a report slug, anything else `resolve` refuses
    else:
        try:
            store.get(db, access.project.id, document_id)
        except NotFoundError:
            # The chart placeholders show this sentence as it stands.
            msg = (
                "The chart shown here was deleted."
                if address.kind == "chart"
                else "The document this points to was deleted."
            )
            raise NotFoundError(msg) from None
    return documents.resolve(db, access, address)


def _document_chart(db: Session, access: Access, address: Address) -> ResolvedChart:
    found = _read(db, access, address)
    assert isinstance(found, ChartDocumentResponse)  # noqa: S101 - a chart address
    row = store.get(db, access.project.id, found.id, "chart")
    newest = store.current(db, [row.id])[row.id]
    before = ChartBody.model_validate(newest.body)
    return ResolvedChart(
        address=str(Address(surface=found.address, version=address.version)),
        place=None,
        document_id=found.id,
        version=found.version.number,
        newest=newest.number,
        pinned=address.version is not None,
        listed=row.listed,
        # The name follows the newest version, which a pin may be behind.
        title=name_after("chart", found.name, before, found.body),
        caption=found.body.caption,
        definition=found.body.definition,
        frame={},
    )


def _board_chart(
    db: Session, access: Access, address: Address, *, draw_hidden: bool
) -> ResolvedChart:
    place, figure = boards.locate(db, access, address, draw_hidden=draw_hidden)
    document = figure.document
    return ResolvedChart(
        address=str(place) if document is None else document.address,
        place=str(place),
        document_id=None if document is None else document.id,
        version=None if document is None else document.version.number,
        newest=None if document is None else document.version.number,
        pinned=False,
        listed=document is None
        or store.get(db, access.project.id, document.id, "chart").listed,
        title=figure.title,
        caption=figure.gist,
        definition=figure.definition,
        frame={},
    )


def _report_chart(
    db: Session, access: Access, address: Address, *, draw_hidden: bool
) -> ResolvedChart:
    report = _read(db, access, Address(surface=address.surface))
    assert isinstance(report, ReportDocumentResponse)  # noqa: S101 - a report address
    leaves = parse_chart_directives(report.body.markdown)
    leaf = next((x for x in leaves if x.attrs.get("id") == address.item), None)
    if leaf is None:
        ids = ", ".join(x.attrs["id"] for x in leaves if x.attrs.get("id"))
        msg = (
            f"Report {report.slug!r} has no chart {address.item!r}. "
            f"Chart ids in it: {ids or 'none'}."
        )
        raise NotFoundError(msg)

    place = str(Address(surface=report.address, section="charts", item=address.item))
    cited = leaf.attrs.get("address")
    if cited is None:
        definition, frame = definition_from_attrs(leaf.attrs)
        chart = ResolvedChart(
            address=place,
            place=place,
            document_id=None,
            version=None,
            newest=None,
            pinned=False,
            listed=True,
            title=title_of(definition),
            caption=None,
            definition=definition,
            frame={},
        )
    else:
        target = Address.parse(cited)
        if target.kind == "report" and target.section is not None:
            msg = (
                f"Chart {address.item!r} cites another report's chart, {cited!r}; "
                "cite that chart's own address instead."
            )
            raise UnprocessableError(msg)
        chart = _cited_chart(db, access, target, draw_hidden=draw_hidden)
        frame = frame_attrs(leaf.attrs)
    return chart.model_copy(
        update={
            "place": place,
            "title": frame.get("title", chart.title),
            "caption": frame.get("caption", chart.caption),
            "frame": frame,
        }
    )
