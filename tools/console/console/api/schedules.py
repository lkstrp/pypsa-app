"""Schedule and settings read models the console API adds to the stored ones."""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 - pydantic reads the annotation
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from console.store.schedules import Settings

if TYPE_CHECKING:
    from console.config import ConsoleConfig


class LastAA(BaseModel):
    """The newest finished A/A batch's split, shown beside the gate."""

    batch: str
    finished_at: datetime | None
    rate_a: float
    rate_b: float
    diff: float
    interval: tuple[float, float] | None


class SettingsOut(Settings):
    """`Settings` as the console reads it.

    Adds the roles each priced model plays and the last A/A result.
    """

    price_roles: dict[str, list[str]] = Field(default_factory=dict)
    last_aa: LastAA | None = None


def price_roles(
    config: ConsoleConfig, session_models: tuple[str, ...]
) -> dict[str, list[str]]:
    """Each priced model with the roles (sim, judge, session) it fills."""
    roles: dict[str, list[str]] = {}
    for role, model in (
        ("sim", config.sim_model),
        ("judge", config.judge_model or config.sim_model),
        *(("session", model) for model in session_models),
    ):
        roles.setdefault(model, []).append(role)
    return roles
