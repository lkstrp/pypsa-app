"""Backend schemas."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class BackendPublicResponse(BaseModel):
    """Backend info visible to regular users."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    is_active: bool


class BackendResponse(BackendPublicResponse):
    """Full backend info for admin endpoints."""

    created_at: datetime
    updated_at: datetime | None = None
    allowlist_user_ids: list[uuid.UUID]
    # Whether an empty user list opens it to every member.
    open_to_members: bool


class BackendAllowlistUpdate(BaseModel):
    """Body replacing a backend's whole allowlist."""

    # Above LIST_MAX, as an instance can have more than 100 users.
    user_ids: list[uuid.UUID] = Field(max_length=10_000)
