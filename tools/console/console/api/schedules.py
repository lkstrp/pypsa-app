"""Schedule and settings read models the console API adds to the stored ones."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import Field

from console.store.schedules import Settings

if TYPE_CHECKING:
    from console.config import ConsoleConfig


class SettingsOut(Settings):
    """`Settings` as the console reads it, with the roles each priced model plays."""

    price_roles: dict[str, list[str]] = Field(default_factory=dict)


def price_roles(config: ConsoleConfig) -> dict[str, list[str]]:
    """Each priced model with the roles (sim, judge) it fills."""
    roles: dict[str, list[str]] = {}
    for role, model in (
        ("sim", config.sim_model),
        ("judge", config.judge_model or config.sim_model),
    ):
        roles.setdefault(model, []).append(role)
    return roles
