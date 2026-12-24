"""The places that show the chart or document an address names."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.models import ProjectRole
from pypsa_app.backend.schemas.address import DOCUMENT_KINDS, Address
from pypsa_app.backend.services import boards
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.boards.uses import board_use, board_uses
from pypsa_app.backend.services.documents import service as documents
from pypsa_app.backend.services.documents.chat_uses import chat_uses
from pypsa_app.backend.services.documents.report_uses import report_uses
from pypsa_app.backend.services.pointers.resolve import resolve_chart

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.documents import DocumentUse
    from pypsa_app.backend.services.access.policy import Access

__all__ = ["uses_of"]


def uses_of(
    db: Session,
    access: Access,
    address: Address | str,
    *,
    session_id: uuid.UUID | None = None,
) -> list[DocumentUse]:
    """Return every place showing what `address` shows, the named place included.

    The conversation `session_id` is left out. A recipe slot nobody adjusted has no
    document, so only the slot and the reports citing it show it.
    """
    require(access, ProjectRole.VIEWER)
    if isinstance(address, str):
        address = Address.parse(address)
    if address.kind in DOCUMENT_KINDS and address.section is None:
        document_id = documents.resolve(db, access, address).id
    else:
        chart = resolve_chart(db, access, address, draw_hidden=True)
        document_id = chart.document_id
        if document_id is None:
            # None for a report's inline chart, which has no slot to list.
            slot = boards.place_of(db, access.project, Address.parse(chart.address))
            if slot is None:
                return []
            return [
                board_use(db, access.project, slot),
                *report_uses(db, access.project, None, [str(slot)]),
            ]
    board = board_uses(db, access.project, document_id)
    places = {use.address for use in board if use.address is not None}
    return [
        *board,
        *report_uses(db, access.project, document_id, places),
        *chat_uses(db, access, document_id, session_id=session_id),
    ]
