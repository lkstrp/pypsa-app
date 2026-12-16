"""Wallet schemas. Money is integer micro-units of the billing currency."""

import uuid

from pydantic import BaseModel, Field

# One billion currency units. Far below the signed 64-bit column limit, so
# summed balances cannot overflow either.
MAX_MICROS = 10**15


class WalletResponse(BaseModel):
    user_id: uuid.UUID
    holder_kind: str
    balance: int
    monthly_credit: int | None
    hard_limit: bool
    currency: str


class WalletUpdate(BaseModel):
    monthly_credit: int | None = Field(default=None, ge=0, le=MAX_MICROS)
    hard_limit: bool | None = None


class WalletGrant(BaseModel):
    amount: int = Field(gt=0, le=MAX_MICROS)
    note: str | None = Field(default=None, max_length=500)
