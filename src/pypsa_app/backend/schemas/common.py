"""Common response schemas shared across routes."""

from typing import Literal

from pydantic import BaseModel, Field

FILTER_Q_MAX = 8000


def name_not_blank(value: str | None) -> str | None:
    # Rejects a name of only whitespace, but keeps a real name as given.
    if value is not None and not value.strip():
        msg = "name must not be blank"
        raise ValueError(msg)
    return value


class ListMeta(BaseModel):
    """List endpoint metadata: pagination offsets and counts."""

    total: int
    offset: int
    limit: int
    count: int


class MessageResponse(BaseModel):
    message: str


class PaginationParams(BaseModel):
    # Bounded here because SQLite clamps a negative offset and postgres raises.
    # The upper bound is the signed 64-bit range both accept for an offset;
    # past it the driver overflows.
    offset: int = Field(0, ge=0, le=2**63 - 1)
    limit: int = Field(100, ge=1, le=500)
    sort_by: str | None = None
    # None lets the endpoint's own default direction apply.
    sort_dir: Literal["asc", "desc"] | None = None


class FilteredListParams(PaginationParams):
    """Pagination plus an optional FilterAst payload used by list endpoints."""

    filter_q: str | None = Field(
        None,
        max_length=FILTER_Q_MAX,
        description="JSON-encoded FilterAst (see backend.listing).",
    )
