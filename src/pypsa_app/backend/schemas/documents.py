"""Document schemas: the kinds' bodies, versions and the document responses."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from pypsa_app.backend.models import ProjectRole
from pypsa_app.backend.schemas.auth import UserPublicResponse
from pypsa_app.backend.schemas.charts import ChartDefinition
from pypsa_app.backend.schemas.common import name_not_blank
from pypsa_app.backend.schemas.maps import MapSpec
from pypsa_app.backend.schemas.tables import TableDefinition

__all__ = [
    "REPORT_TEXT_MAX",
    "ChartBody",
    "ChartDocumentResponse",
    "ChatOrigin",
    "DocumentCreate",
    "DocumentKind",
    "DocumentListItem",
    "DocumentResponse",
    "DocumentSave",
    "DocumentUse",
    "MapDocumentResponse",
    "MapSpec",
    "ReportBody",
    "ReportDocumentResponse",
    "TableBody",
    "TableDocumentResponse",
    "VersionInfo",
]

REPORT_TEXT_MAX = 200_000

type DocumentKind = Literal["report", "map", "chart", "table"]


class ReportBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    markdown: str = ""


class ChartBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    definition: ChartDefinition
    caption: str | None = None


class TableBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    definition: TableDefinition
    caption: str | None = None


class ChatOrigin(BaseModel):
    """The chat a version was made in; the ids only for the conversation's owner."""

    by: str
    session_id: UUID | None = None
    message_id: UUID | None = None


class VersionInfo(BaseModel):
    number: int
    author: UserPublicResponse | None
    by_assistant: bool
    chat: ChatOrigin | None
    created_at: datetime


class _DocumentFields(BaseModel):
    id: UUID
    project_id: UUID
    name: str
    slug: str | None
    address: str
    listed: bool
    version: VersionInfo
    effective_role: ProjectRole
    created_at: datetime
    updated_at: datetime


class DocumentListItem(_DocumentFields):
    kind: DocumentKind


class ReportDocumentResponse(_DocumentFields):
    kind: Literal["report"]
    body: ReportBody


class MapDocumentResponse(_DocumentFields):
    kind: Literal["map"]
    body: MapSpec


class ChartDocumentResponse(_DocumentFields):
    kind: Literal["chart"]
    body: ChartBody


class TableDocumentResponse(_DocumentFields):
    kind: Literal["table"]
    body: TableBody


type DocumentResponse = Annotated[
    ReportDocumentResponse
    | MapDocumentResponse
    | ChartDocumentResponse
    | TableDocumentResponse,
    Field(discriminator="kind"),
]


class DocumentUse(BaseModel):
    """One place that shows a chart or a document.

    `address` names the place on a board or in a report. `session_id` is set only
    for the conversation's owner.
    """

    holder: Literal["board", "report", "chat", "layout"]
    address: str | None
    title: str
    pinned: bool
    session_id: UUID | None


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Create(_Request):
    name: str = Field(min_length=1, max_length=255)

    _name_not_blank = field_validator("name")(name_not_blank)


class ReportDocumentCreate(_Create):
    kind: Literal["report"]
    body: ReportBody | None = None


class MapDocumentCreate(_Create):
    kind: Literal["map"]
    body: MapSpec | None = None


class ChartDocumentCreate(_Request):
    """A chart without a name takes the one its definition implies."""

    name: str | None = Field(default=None, min_length=1, max_length=255)
    kind: Literal["chart"]
    body: ChartBody

    _name_not_blank = field_validator("name")(name_not_blank)


class TableDocumentCreate(_Request):
    """A table without a name takes the one its definition implies."""

    name: str | None = Field(default=None, min_length=1, max_length=255)
    kind: Literal["table"]
    body: TableBody

    _name_not_blank = field_validator("name")(name_not_blank)


type DocumentCreate = Annotated[
    ReportDocumentCreate
    | MapDocumentCreate
    | ChartDocumentCreate
    | TableDocumentCreate,
    Field(discriminator="kind"),
]


class _Save(_Request):
    """A save made from `version`; `autosave` marks an editor's rest-save."""

    version: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=255)
    autosave: bool = False

    _name_not_blank = field_validator("name")(name_not_blank)


class ReportDocumentSave(_Save):
    kind: Literal["report"]
    body: ReportBody | None = None


class MapDocumentSave(_Save):
    kind: Literal["map"]
    body: MapSpec | None = None


class ChartDocumentSave(_Save):
    kind: Literal["chart"]
    body: ChartBody | None = None


class TableDocumentSave(_Save):
    kind: Literal["table"]
    body: TableBody | None = None


type DocumentSave = Annotated[
    ReportDocumentSave | MapDocumentSave | ChartDocumentSave | TableDocumentSave,
    Field(discriminator="kind"),
]
