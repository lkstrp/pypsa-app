"""Pointer wire types for the chart an address shows."""

from __future__ import annotations

from typing import Literal
from uuid import UUID  # noqa: TC003

from pydantic import BaseModel

from pypsa_app.backend.schemas.boards import RowChange  # noqa: TC001
from pypsa_app.backend.schemas.charts import ChartDefinition  # noqa: TC001
from pypsa_app.backend.schemas.documents import DocumentUse  # noqa: TC001

__all__ = ["AdjustedChart", "ResolvedChart"]


class ResolvedChart(BaseModel):
    """A chart as an address shows it.

    `address` is what the pointer cites and `place` the board figure or report
    chart that was asked for. A chart without a document, such as an unadjusted
    recipe slot, has no `document_id` and no versions.
    """

    address: str
    place: str | None
    document_id: UUID | None
    version: int | None
    newest: int | None
    pinned: bool
    listed: bool
    title: str
    caption: str | None
    definition: ChartDefinition
    frame: dict[str, str]  # the frame attrs a report directive sets


class AdjustedChart(BaseModel):
    """What adjusting a chart left.

    `address` pins the chart that holds the new definition. `place` is the one place
    that changed, or for a change everywhere the one that was asked through. `uses`
    are the other places as they were before. `rows` are the board rows changed, for
    undo, and `documents` the listed documents written.
    """

    address: str
    title: str
    place: str | None
    copied: bool
    uses: list[DocumentUse]
    rows: list[RowChange]
    documents: dict[UUID, Literal["created", "edited"]]
