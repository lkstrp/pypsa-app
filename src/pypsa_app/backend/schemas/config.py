"""Config wire types: a project's named drafts, their change sets and revisions."""

from datetime import datetime
from typing import Any, Literal, Self
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

__all__ = [
    "ChangeEntry",
    "ConfigBase",
    "ConfigCreate",
    "ConfigDetail",
    "ConfigListResponse",
    "ConfigRename",
    "ConfigSummary",
    "DraftChange",
    "DraftWrite",
    "RevisionCreate",
    "RevisionDetail",
    "RevisionListResponse",
    "RevisionSummary",
]


class ConfigCreate(BaseModel):
    """A new config, based on the workflow default or on another config."""

    name: str
    based_on: str | None = Field(
        default=None, description="Id or name of the config to base this on"
    )


class ConfigRename(BaseModel):
    name: str


class DraftChange(BaseModel):
    """One draft write: set a dotted path to a value, or unset it."""

    path: str
    op: Literal["set", "unset"]
    value: Any = None

    @model_validator(mode="after")
    def _set_needs_a_value(self) -> Self:
        if self.op == "set" and "value" not in self.model_fields_set:
            msg = "a set change needs a value (use null to set null)"
            raise ValueError(msg)
        return self


class DraftWrite(BaseModel):
    """An atomic batch of draft writes."""

    changes: list[DraftChange]


class RevisionCreate(BaseModel):
    note: str | None = None


class ConfigBase(BaseModel):
    kind: Literal["workflow", "config"]
    config_id: UUID | None = None
    name: str | None = None


class ChangeEntry(BaseModel):
    """One change of a change set and who wrote it."""

    path: str
    op: Literal["set", "unset"]
    value: Any = None
    author_kind: Literal["user", "assistant", "import"]
    author_id: UUID | None = None
    author_name: str | None = None
    written_at: datetime | None = None


class ConfigSummary(BaseModel):
    id: UUID
    name: str
    base: ConfigBase
    draft_version: int
    newest_revision: int | None
    created_at: datetime
    updated_at: datetime


class ConfigDetail(ConfigSummary):
    change_set: list[ChangeEntry]
    resolved: Any | None = Field(
        description="The draft folded over its base; null without a workflow"
    )


class ConfigListResponse(BaseModel):
    data: list[ConfigSummary]


class RevisionSummary(BaseModel):
    number: int
    note: str | None
    workflow_sha: str
    author_kind: Literal["user", "assistant", "import"]
    author_id: UUID | None
    author_name: str | None
    created_at: datetime


class RevisionDetail(RevisionSummary):
    change_set: list[ChangeEntry]
    base_revision: int | None = Field(
        description="Number of the base config's revision this resolved against"
    )
    resolved: Any


class RevisionListResponse(BaseModel):
    data: list[RevisionSummary]
