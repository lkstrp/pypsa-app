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


class BackendAllowlistUser(BaseModel):
    """A user listed on a backend."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    username: str
    email: str | None


class BackendResponse(BackendPublicResponse):
    """Full backend info for admin endpoints."""

    created_at: datetime
    updated_at: datetime | None = None
    # The stored flag, which closes it to members who are not listed.
    restricted: bool
    # Open sign-up closes this kind to unlisted members, whatever the flag says.
    signup_closed: bool
    # Whether every member can use it right now.
    open_to_members: bool
    # Whether a rate is entered for the name, null when the price is not per name.
    priced: bool | None
    # Sorted by username.
    allowlist_users: list[BackendAllowlistUser]


class BackendAllowlistUpdate(BaseModel):
    """Body replacing a backend's restriction and its whole allowlist."""

    restricted: bool
    # Above LIST_MAX, as an instance can have more than 100 users.
    user_ids: list[uuid.UUID] = Field(max_length=10_000)
