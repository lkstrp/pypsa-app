"""Users, their roles and the account records around them."""

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    TIMESTAMP,
    ColumnElement,
    ForeignKey,
    Index,
    String,
)
from sqlalchemy.orm import (
    Mapped,
    mapped_column,
)
from sqlalchemy.sql import func

from pypsa_app.backend.models.base import Base, Created, RowId, str_enum, utcnow


class UserRole(enum.StrEnum):
    """A user's instance-wide admin role, distinct from account status.

    A disabled admin still carries the ADMIN role, it just cannot sign in.
    """

    ADMIN = "admin"
    MEMBER = "member"


class UserStatus(enum.StrEnum):
    """A user account's lifecycle state, independent of its role."""

    PENDING = "pending"
    ACTIVE = "active"
    DISABLED = "disabled"


class User(Base):
    __tablename__ = "users"

    # Primary key
    id: Mapped[RowId]

    # User profile
    username: Mapped[str] = mapped_column(String(255))
    email: Mapped[str | None] = mapped_column(String(255), unique=True, index=True)
    # True once the address is proven or an admin vouched for it.
    email_confirmed: Mapped[bool] = mapped_column(default=False)
    avatar_url: Mapped[str | None] = mapped_column(String(512))

    # Argon2id hash, null for the system user.
    password_hash: Mapped[str | None] = mapped_column(String(255))

    # Timestamps
    created_at: Mapped[Created | None]
    last_login: Mapped[datetime | None] = mapped_column(TIMESTAMP)

    # Role gates instance administration (admin or member)
    role: Mapped[UserRole] = mapped_column(
        str_enum(UserRole),
        default=UserRole.MEMBER,
        nullable=False,
        index=True,
    )
    # Account lifecycle, gates sign-in only.
    status: Mapped[UserStatus] = mapped_column(
        str_enum(UserStatus),
        default=UserStatus.PENDING,
        nullable=False,
        index=True,
    )

    # Emails are one mailbox whatever their case, rows stored mixed-case included.
    # Usernames keep their typed case but are unique whatever it is.
    __table_args__ = (
        Index("uq_users_email_lower", func.lower(email), unique=True),
        Index("uq_users_username_lower", func.lower(username), unique=True),
    )

    def update_last_login(self) -> None:
        """Update last login timestamp to current time."""
        self.last_login = utcnow()


def email_matches(email: str) -> ColumnElement[bool]:
    """Case-insensitive match on `User.email`, so mixed-case rows still match."""
    return func.lower(User.email) == email.lower()


def username_matches(name: str) -> ColumnElement[bool]:
    """Case-insensitive match on `User.username`, folded in SQL like its index.

    SQLite's `lower()` folds ASCII only, so non-ASCII case variants differ there.
    """
    return func.lower(User.username) == func.lower(name)


class SignIn(Base):
    """One signed-in browser. Its cookie holds the secret, the row only the hash."""

    __tablename__ = "sign_ins"

    # sha256 hex of the cookie's secret.
    secret_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    # Both from the database clock, `db_now`.
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP)
    last_used_at: Mapped[datetime] = mapped_column(TIMESTAMP)


class PasswordResetLink(Base):
    """An open link that sets a new password. An account can have several.

    The mail holds the token, the row only the hash.
    """

    __tablename__ = "password_reset_links"

    # sha256 hex of the emailed token.
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    # Compared on use, so that a changed account address ends the link.
    email: Mapped[str] = mapped_column(String(255))
    expires_at: Mapped[datetime] = mapped_column(TIMESTAMP, index=True)


class PendingSignup(Base):
    """A self-service signup awaiting email confirmation.

    An address can have several, each with its own name, password and link.
    """

    __tablename__ = "pending_signups"

    id: Mapped[RowId]
    # Not unique: the first signup to confirm wins the name.
    username: Mapped[str] = mapped_column(String(255))
    email: Mapped[str] = mapped_column(String(255), index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    # sha256 hex of the emailed token. Null until the email job mints one.
    token_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    created_at: Mapped[Created | None]
    expires_at: Mapped[datetime] = mapped_column(TIMESTAMP, index=True)
