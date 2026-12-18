"""Outbox tables: rows written with a change and delivered later by a job."""

import enum
import uuid
from datetime import datetime

from sqlalchemy import TIMESTAMP, String, Text
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from pypsa_app.backend.models.base import Base, str_enum


class DeliveryState:
    """Delivery columns shared by outbox tables.

    An open row has neither ``sent_at`` nor ``failed_at``. The subclass supplies ``id``.
    """

    id: Mapped[uuid.UUID]
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, server_default=func.now(), nullable=False
    )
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


class Email(DeliveryState, Base):
    """An account email waiting for, or past, delivery.

    ``ref_id`` carries no foreign key, as the signup or user it renders from may be
    deleted while the email waits.
    """

    __tablename__ = "emails"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    template: Mapped[EmailTemplate] = mapped_column(str_enum(EmailTemplate))
    # Pending signup id for verification, user id for new_user_pending and
    # account_approved, None for signup_attempt.
    ref_id: Mapped[uuid.UUID | None]
    # The address for signup_attempt (no row holds it) and for each admin's
    # new_user_pending copy.
    recipient: Mapped[str | None] = mapped_column(String(255))
