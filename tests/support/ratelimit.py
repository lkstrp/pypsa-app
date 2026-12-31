"""Rate limiting on a test app, which is otherwise unlimited."""

from __future__ import annotations

from typing import TYPE_CHECKING

from limits.aio.storage import MemoryStorage

from pypsa_app.backend import settings as settings_module
from pypsa_app.backend.api.ratelimit import build_rate_limiter
from tests.support.settings import settings_override

if TYPE_CHECKING:
    from fastapi import FastAPI


def limit_expensive_to_one(app: FastAPI) -> None:
    """Allow one request a minute on the expensive tier."""
    settings_override(mode="server", infra={"ratelimit_expensive": "1/minute"})
    app.state.rate_limiter = build_rate_limiter(
        settings_module.settings.infra, storage=MemoryStorage()
    )


def limit_tiers(app: FastAPI, **tiers: str) -> None:
    """Limit the named tiers, keeping every other setting as installed."""
    update = {f"ratelimit_{name}": limit for name, limit in tiers.items()}
    app.state.rate_limiter = build_rate_limiter(
        settings_module.settings.infra.model_copy(update=update),
        storage=MemoryStorage(),
    )
