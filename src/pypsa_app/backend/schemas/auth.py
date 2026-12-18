"""Authentication request and response schemas."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, EmailStr, Field

from pypsa_app.backend.models import UserRole
from pypsa_app.backend.schemas.common import ListMeta

NormalizedEmail = Annotated[EmailStr, AfterValidator(str.lower)]

# Server-side floor, no complexity rules.
MIN_PASSWORD_LENGTH: int = 8

# A new or replacement password. The server floor is the only rule, with no
# complexity checks. Below the floor is a 422 from schema validation.
NewPassword = Annotated[str, Field(min_length=MIN_PASSWORD_LENGTH, max_length=128)]


class UserPublicResponse(BaseModel):
    """Minimal public user info for embedding in other responses."""

    id: UUID
    username: str
    avatar_url: str | None = None

    model_config = ConfigDict(from_attributes=True)


class UserResponse(UserPublicResponse):
    """Full user information response."""

    email: str | None = None
    role: str
    status: str
    created_at: datetime
    last_login: datetime | None = None
    # Set on the admin list when billing gating is on.
    balance: int | None = None


class UserListResponse(BaseModel):
    """Paginated list of users."""

    data: list[UserResponse]
    meta: ListMeta


class UserRoleUpdate(BaseModel):
    """Request body for role update."""

    role: UserRole


class UserCreate(BaseModel):
    """Request body for an admin creating an active user with a password."""

    username: str = Field(..., min_length=1, max_length=255)
    password: NewPassword
    email: NormalizedEmail | None = None
    role: UserRole = UserRole.MEMBER
    avatar_url: str | None = Field(None, max_length=512)


class PasswordResetRequest(BaseModel):
    """Admin-set replacement password for another user. No current password."""

    password: NewPassword


class AccountCreateRequest(BaseModel):
    """Credentials for creating an account, shared by /setup and /register."""

    username: str = Field(min_length=1, max_length=255)
    email: NormalizedEmail
    password: NewPassword


class SetupRequest(AccountCreateRequest):
    """Body for the first-run admin bootstrap."""


class RegisterRequest(AccountCreateRequest):
    """Body for self-service registration."""


class RegisterResponse(BaseModel):
    """What register did. No user data returns before the address is verified."""

    outcome: Literal["verify_email", "pending", "active"]


class VerifyRequest(BaseModel):
    """Body for confirming a pending signup with the emailed token and its password."""

    token: str = Field(min_length=1, max_length=256)
    password: str = Field(min_length=1, max_length=128)


class VerifyResponse(BaseModel):
    """The status of the account a confirmed signup created."""

    status: Literal["pending", "active"]


class ResendVerificationRequest(BaseModel):
    """Body for asking for a fresh verification link."""

    email: NormalizedEmail


class LoginRequest(BaseModel):
    """Body for password login. The identifier is a username or an email."""

    identifier: str = Field(min_length=1, max_length=255)
    # No floor here. A short wrong password must read as 401, not leak the rule.
    password: str = Field(min_length=1, max_length=128)


class PasswordChangeRequest(BaseModel):
    """Body for a signed-in user changing their own password."""

    current_password: str = Field(min_length=1, max_length=128)
    new_password: NewPassword
