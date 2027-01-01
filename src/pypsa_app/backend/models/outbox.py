"""Outbox tables: rows written with a change and delivered later by a job."""

import enum
import uuid
from datetime import datetime

from sqlalchemy import TIMESTAMP, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from pypsa_app.backend.models.base import Base, Created, RowId, str_enum


class DeliveryState:
    """Delivery columns shared by outbox tables.

    An open row has neither ``sent_at`` nor ``failed_at``.
    """

    id: Mapped[RowId]
    created_at: Mapped[Created]
    sent_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    failed_at: Mapped[datetime | None] = mapped_column(TIMESTAMP)
    last_error: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(default=0, nullable=False)


class EmailTemplate(enum.StrEnum):
    """Which account email a row renders."""

    VERIFICATION = "verification"
    SIGNUP_ATTEMPT = "signup_attempt"
    NEW_USER_PENDING = "new_user_pending"
    ACCOUNT_APPROVED = "account_approved"
    PASSWORD_RESET = "password_reset"  # noqa: S105


class Email(DeliveryState, Base):
    """An account email waiting for, or past, delivery.

    ``ref_id`` carries no foreign key, as the signup or user it renders from may be
    deleted while the email waits.
    """

    __tablename__ = "emails"

    template: Mapped[EmailTemplate] = mapped_column(str_enum(EmailTemplate))
    # Pending signup id for verification, user id for new_user_pending and
    # account_approved, None for signup_attempt and password_reset.
    ref_id: Mapped[uuid.UUID | None]
    # The address for verification, signup_attempt and password_reset, which the mail
    # limit counts by, and for each admin's new_user_pending copy. For password_reset
    # it is the typed one, whether or not an account has it.
    recipient: Mapped[str | None] = mapped_column(String(255), index=True)
