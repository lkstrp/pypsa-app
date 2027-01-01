"""Unit prices from the billing settings, in micro-units of the billing currency."""

from decimal import Decimal

from pypsa_app.backend.models import Meter
from pypsa_app.backend.settings import LlmPrice, current

_SECONDS_PER_HOUR = Decimal(3600)
# Currency per million tokens is micro-units per token, so token prices pass through.
_MICRO = Decimal(1_000_000)


def llm_price(model: str) -> LlmPrice | None:
    return current().billing.llm_prices.get(model)


def backend_priced(name: str) -> bool:
    """Whether a rate is entered for the compute backend, 0 included."""
    return name in current().billing.backend_core_hour_rates


def token_unit_prices(price: LlmPrice) -> dict[str, Decimal]:
    """Micro-units per token for each token class."""
    return {
        name: Decimal(str(getattr(price, name)))
        for name in ("input", "output", "cache_read", "cache_write")
    }


def _per_core_second(core_hour_rate: float) -> Decimal:
    return Decimal(str(core_hour_rate)) * _MICRO / _SECONDS_PER_HOUR


def exec_unit_price() -> Decimal:
    """Micro-units per exec-host core-second."""
    return _per_core_second(current().billing.exec_cpu_hour_rate)


def backend_unit_price(name: str) -> Decimal:
    """Micro-units per core-second on a compute backend, zero when unpriced."""
    return _per_core_second(current().billing.backend_core_hour_rates.get(name, 0))


def unit_price(meter: Meter, resource: str) -> Decimal:
    """Micro-units per core-second of `resource` on `meter`."""
    if meter is Meter.COMPUTE:
        return backend_unit_price(resource)
    return exec_unit_price()


def any_priced() -> bool:
    """Whether any price is set, so a zero total reads as free or as unpriced."""
    settings = current()
    return (
        bool(settings.billing.llm_prices)
        or settings.billing.exec_cpu_hour_rate > 0
        or any(rate > 0 for rate in settings.billing.backend_core_hour_rates.values())
    )
