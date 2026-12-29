"""Board wire types: the figures a record's board shows and how one is placed."""

from __future__ import annotations

from typing import Literal, Self
from uuid import UUID  # noqa: TC003

from pydantic import BaseModel, ConfigDict, Field, model_validator

from pypsa_app.backend.models.boards import EntryOrigin  # noqa: TC001
from pypsa_app.backend.schemas.catalogue import CatalogueEntry  # noqa: TC001
from pypsa_app.backend.schemas.charts import ChartDefinition  # noqa: TC001
from pypsa_app.backend.schemas.documents import DocumentListItem  # noqa: TC001
from pypsa_app.backend.schemas.limits import Name, Note  # noqa: TC001

__all__ = [
    "MAX_BOARD_ENTRIES",
    "MAX_PLACED",
    "AddEntry",
    "Board",
    "BoardFigure",
    "BoardOrder",
    "FigureOrigin",
    "HiddenFigure",
    "PlaceAddress",
    "PlaceDefinition",
    "PlaceEntry",
    "PlaceItem",
    "PlacedEntry",
    "RowChange",
    "ScopeKind",
]

# Entries added by hand or by the assistant, and the figures of one placement.
MAX_BOARD_ENTRIES = 200
MAX_PLACED = 20

type ScopeKind = Literal["results", "inputs", "compare", "figure"]
type FigureOrigin = Literal["catalogue", "asked", "adjusted", "added"]


class BoardFigure(BaseModel):
    """One figure on a board: `slug` is set for a catalogue slot.

    `document` is the chart document a stored figure shows, None for a default.
    """

    entry_id: str
    slug: str | None
    definition: ChartDefinition
    title: str
    gist: str | None
    origin: FigureOrigin
    document: DocumentListItem | None


class HiddenFigure(BaseModel):
    """A catalogue slot the user hid."""

    slug: str
    title: str


class Board(BaseModel):
    """A record's board: its figures, the hidden slots and the skipped entries.

    `missing` are the entry ids of added figures whose chart was deleted.
    """

    scope_kind: ScopeKind
    scope_id: str
    name: str
    version: str
    figures: list[BoardFigure]
    hidden: list[HiddenFigure]
    skipped: list[CatalogueEntry]
    missing: list[str]


class AddEntry(BaseModel):
    """What the user adds to a board by hand.

    Either a definition with the title they gave it, or an existing chart's address.
    """

    model_config = ConfigDict(extra="forbid")

    definition: ChartDefinition | None = None
    title: Name | None = Field(default=None, min_length=1)
    caption: Note | None = None
    address: Name | None = Field(
        default=None,
        min_length=1,
        description="An existing chart as `chart:<uuid>[@<n>]`.",
    )

    @model_validator(mode="after")
    def _one_source(self) -> Self:
        if self.address is None:
            if self.definition is None or self.title is None:
                msg = "give a definition with a title, or an address"
                raise ValueError(msg)
        elif (self.definition, self.title, self.caption) != (None, None, None):
            msg = "an address takes no definition, title or caption"
            raise ValueError(msg)
        return self


class BoardOrder(BaseModel):
    """The appended entry ids of a board, in the order to store them."""

    model_config = ConfigDict(extra="forbid")

    entry_ids: list[Name] = Field(max_length=MAX_BOARD_ENTRIES)


class PlaceDefinition(BaseModel):
    """A figure to place on a board."""

    model_config = ConfigDict(extra="forbid")

    definition: ChartDefinition
    caption: Note | None = None


class PlaceEntry(BaseModel):
    """A figure already on the board, pointed at by its slug or row id."""

    model_config = ConfigDict(extra="forbid")

    entry: Name = Field(min_length=1)


class PlaceAddress(BaseModel):
    """An existing chart to place, by its `chart:<uuid>[@<n>]` address."""

    model_config = ConfigDict(extra="forbid")

    address: Name = Field(min_length=1)


type PlaceItem = PlaceDefinition | PlaceEntry | PlaceAddress


class RowChange(BaseModel):
    """A board row that was made or repointed, for undo to take back.

    `before` and `after` are the chart documents it pointed to, and `made` is set for
    a row that was added. `origin` is the one a repointed row had before.
    """

    entry_id: UUID
    before: UUID | None
    after: UUID
    made: bool
    origin: EntryOrigin | None = None


class PlacedEntry(BaseModel):
    """What one placed item became: a new entry, or one already on the board.

    `document_id` is the chart document behind a stored entry. `document` is set when
    the placement created it. `row` is the change to the board's rows, if it made
    one.
    """

    entry_id: str
    title: str
    gist: str | None
    origin: FigureOrigin
    existing: bool
    document_id: UUID | None = None
    document: Literal["created"] | None = None
    row: RowChange | None = Field(default=None, exclude=True)
