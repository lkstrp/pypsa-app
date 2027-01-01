"""Billing: currency, prices and credits."""

from pydantic import BaseModel, ConfigDict, Field

from pypsa_app.backend.settings.common import (
    LlmPrice,
)


class BillingSettings(BaseModel):
    """Billing: currency, prices and credits."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    currency: str = Field(
        default="EUR",
        description="Currency code the usage ledger and its prices are denominated in.",
        json_schema_extra={"scope": "both", "category": "Billing", "editable": "live"},
    )

    llm_prices: dict[str, LlmPrice] = Field(
        default_factory=dict,
        description=(
            "LLM price per model id, as JSON, in the billing currency per million "
            'tokens: {"model-id": {"input": 3, "output": 15, "cache_read": 0.3, '
            '"cache_write": 3.75}}. A model without an entry is metered at zero.'
        ),
        json_schema_extra={
            "restricts": True,
            "scope": "both",
            "category": "Billing",
            "editable": "live",
        },
    )

    exec_cpu_hour_rate: float = Field(
        default=0,
        ge=0,
        description=(
            "Price of one exec-host cpu-hour in the billing currency, for run VMs, "
            "tool calls and dry runs alike. Run VMs are billed on their CPU count "
            "times the wall-clock span from launch to the exit the worker sees."
        ),
        json_schema_extra={
            "restricts": True,
            "scope": "both",
            "category": "Billing",
            "editable": "live",
        },
    )

    backend_core_hour_rates: dict[str, float] = Field(
        default_factory=dict,
        description=(
            "Price of one core-hour per compute backend name, as JSON, in the "
            "billing currency. A backend without an entry is metered at zero."
        ),
        json_schema_extra={
            "restricts": True,
            "scope": "both",
            "category": "Billing",
            "editable": "live",
        },
    )

    enabled: bool = Field(
        default=False,
        description=(
            "Gate turns and run dispatch on each user's wallet balance, and top "
            "wallets up monthly. Off leaves usage metered but never refused."
        ),
        json_schema_extra={
            "restricts": True,
            "scope": "server",
            "category": "Billing",
            "editable": "live",
        },
    )

    default_monthly_credit: float | None = Field(
        default=None,
        ge=0,
        # MAX_MICROS of schemas/wallets.py in currency units.
        le=10**9,
        description=(
            "Monthly credit in the billing currency that seeds each new wallet. "
            "Unset or 0 means new accounts are refused until an admin gives "
            "credit. It never means no limit."
        ),
        json_schema_extra={
            "scope": "server",
            "category": "Billing",
            "editable": "live",
        },
    )

    signup_credit: float | None = Field(
        default=None,
        ge=0,
        # MAX_MICROS of schemas/wallets.py in currency units.
        le=10**9,
        description=(
            "Credit in the billing currency given once to each account made while "
            "`billing.enabled` is on. Unset or 0 gives nothing. A change does not "
            "touch existing accounts. Without email confirmation and without "
            "approval of sign-ups, anybody can make many accounts with credit."
        ),
        json_schema_extra={
            "scope": "server",
            "category": "Billing",
            "editable": "live",
        },
    )
