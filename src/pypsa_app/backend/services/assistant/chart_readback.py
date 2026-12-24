"""Read back the chart a chat, board figure or report address shows."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pypsa_app.backend.schemas.address import Address
from pypsa_app.backend.schemas.directive import (
    chart_directive,
    cite_directive,
    definition_payload,
    set_directive_id,
)
from pypsa_app.backend.services import pointers

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.pointers import ResolvedChart
    from pypsa_app.backend.services.access.policy import Access

__all__ = ["read_chart_action"]


def _directive(shown: ResolvedChart) -> str:
    """Return the report line that draws the chart, keeping a report chart's id."""
    place = None if shown.place is None else Address.parse(shown.place)
    item = place.item if place is not None and place.kind == "report" else None
    if item is not None and shown.address == shown.place:
        # the report holds the definition itself, so there is nothing to cite
        return set_directive_id(chart_directive(shown.definition, shown.frame), item)
    return cite_directive(shown.address, item, shown.frame)


def read_chart_action(db: Session, access: Access, address: str) -> dict[str, Any]:
    """Return the chart at `address`, its definition and its directive line."""
    shown = pointers.resolve_chart(db, access, address, draw_hidden=True)
    return {
        **shown.model_dump(
            mode="json",
            include={
                "address",
                "place",
                "version",
                "newest",
                "title",
                "caption",
                "frame",
            },
        ),
        "definition": definition_payload(shown.definition),
        "directive": _directive(shown),
    }
