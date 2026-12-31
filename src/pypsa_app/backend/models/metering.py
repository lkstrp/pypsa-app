"""The usage ledger."""

import enum
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    TIMESTAMP,
    BigInteger,
    ForeignKey,
    Index,
    Numeric,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from pypsa_app.backend.models.base import Base, str_enum, utcnow


class LedgerKind(enum.StrEnum):
    USAGE = "usage"
    GRANT = "grant"
    TOPUP = "topup"
    SIGNUP = "signup"
    PURCHASE = "purchase"


class Meter(enum.StrEnum):
    LLM = "llm"
    COMPUTE = "compute"
    EXEC = "exec"


class LedgerEntry(Base):
    """One signed money movement, usage negative and credits positive.

    A run job has one entry, raised in place as its use grows. Every other row is
    append-only. Amounts are integer micro-units of the billing currency.
    """

    __tablename__ = "ledger"
    __table_args__ = (
        # Null parts are distinct, so an answer or a tool call may write several rows.
        Index(
            "uq_ledger_source",
            "source_kind",
            "source_id",
            "source_part",
            unique=True,
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP, default=utcnow, server_default=func.now(), nullable=False
    )
    # RESTRICT keeps a user with ledger rows from being deleted.
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True, nullable=False
    )
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), index=True, nullable=True
    )
    kind: Mapped[LedgerKind] = mapped_column(str_enum(LedgerKind), nullable=False)
    meter: Mapped[Meter | None] = mapped_column(str_enum(Meter), nullable=True)
    # The model id, backend name or exec-host class.
    resource: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # "token" or "core_second".
    unit: Mapped[str | None] = mapped_column(String(32), nullable=True)
    quantity: Mapped[Decimal] = mapped_column(
        Numeric(24, 6), default=Decimal(0), nullable=False
    )
    # Micro-units per unit.
    unit_price: Mapped[Decimal] = mapped_column(
        Numeric(24, 9), default=Decimal(0), nullable=False
    )
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # "message", "run" or "exec_call".
    source_kind: Mapped[str | None] = mapped_column(String(32), nullable=True)
    source_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # The scheduler job id, "vm", or null.
    source_part: Mapped[str | None] = mapped_column(String(255), nullable=True)
    detail: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
