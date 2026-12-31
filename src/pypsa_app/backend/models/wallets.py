"""Wallets, the credit rules behind a user's ledger balance."""

import uuid
from datetime import date

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    ForeignKey,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column

from pypsa_app.backend.models.base import Base, Created, RowId


class Wallet(Base):
    """A user's credit rules. The balance has no column, it is the ledger sum."""

    __tablename__ = "wallets"

    id: Mapped[RowId]
    created_at: Mapped[Created]
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    # Micro-units topped up to each month, null for no monthly credit.
    monthly_credit: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    no_limit: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )
    # First day of the last month that received a top-up.
    topup_month: Mapped[date | None] = mapped_column(Date, nullable=True)
