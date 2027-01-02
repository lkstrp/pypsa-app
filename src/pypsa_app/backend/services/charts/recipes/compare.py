"""The compare recipes: which charts a set of members can draw side by side."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.schemas.charts import CompareChart, CompareForm, CompareQuery
from pypsa_app.backend.services.charts.recipes.results import loaded_carriers

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pypsa_app.backend.schemas.catalogue import SkipReason
    from pypsa_app.backend.services.charts.recipes.types import (
        ComparedMember,
        RunSubject,
    )

MIN_MEMBERS = 2


def _natural(text: str) -> list[tuple[int, int, str]]:
    """Sort key that orders digit runs numerically."""
    return [
        (0, int(part), "") if part.isdigit() else (1, 0, part)
        for part in re.split(r"(\d+)", text)
        if part
    ]


def _mixed(members: Sequence[ComparedMember]) -> bool:
    scenarios = {m.scenario for m in members}
    horizons = {m.horizon for m in members}
    return len(scenarios) > 1 and len(horizons) > 1


def _ordered(members: Sequence[ComparedMember]) -> list[ComparedMember]:
    """Member order, or horizon-major when scenarios and horizons both vary."""
    if not _mixed(members):
        return list(members)
    return sorted(members, key=lambda m: _natural(m.horizon or ""))


def _chart(
    members: Sequence[ComparedMember],
    form: CompareForm,
    *,
    facets: bool = False,
    **query: Any,
) -> CompareChart:
    ordered = _ordered(members)
    return CompareChart(
        source="compare",
        form=form,
        query=CompareQuery(**query),
        networks=[m.id for m in ordered],
        labels={m.id: m.label for m in ordered},
        facet="horizon" if facets and _mixed(members) else None,
    )


def scorecard(members: Sequence[ComparedMember]) -> CompareChart | SkipReason:
    return _chart(members, "scorecard")


def total_system_cost(members: Sequence[ComparedMember]) -> CompareChart | SkipReason:
    return _chart(members, "stacked", facets=True, metric="system_cost", by="cost_type")


def system_cost_change(members: Sequence[ComparedMember]) -> CompareChart | SkipReason:
    return _chart(members, "delta", metric="system_cost", by="sector")


def emissions(members: Sequence[ComparedMember]) -> CompareChart | SkipReason:
    if not all(m.profile.atmosphere or m.profile.emission_factors for m in members):
        return "NO_EMISSIONS"
    return _chart(members, "stacked", facets=True, metric="emissions", by="sector")


def _electricity(members: Sequence[ComparedMember]) -> str | None:
    """Return the first member's electricity carrier, None unless all have one."""
    if not all(m.profile.electricity for m in members):
        return None
    return members[0].profile.electricity


def power_capacity(members: Sequence[ComparedMember]) -> CompareChart | SkipReason:
    carrier = _electricity(members)
    if carrier is None:
        return "NO_ELECTRICITY"
    return _chart(
        members,
        "stacked",
        facets=True,
        metric="optimal_capacity",
        by="carrier",
        bus_carrier=carrier,
    )


def generation_mix(members: Sequence[ComparedMember]) -> CompareChart | SkipReason:
    carrier = _electricity(members)
    if carrier is None:
        return "NO_ELECTRICITY"
    return _chart(
        members,
        "stacked",
        facets=True,
        metric="supply",
        by="carrier",
        bus_carrier=carrier,
        relative="share",
    )


def storage(members: Sequence[ComparedMember]) -> CompareChart | SkipReason:
    if not any(m.profile.storage_carriers for m in members):
        return "NO_STORAGE"
    return _chart(
        members,
        "stacked",
        facets=True,
        metric="optimal_capacity",
        by="carrier",
        storage=True,
    )


def _loaded_in(member: ComparedMember, name: str) -> bool:
    return name in loaded_carriers(member.profile)


def mean_prices(members: Sequence[ComparedMember]) -> CompareChart | SkipReason:
    first, *rest = members
    loaded = loaded_carriers(first.profile)
    common = [name for name in loaded if all(_loaded_in(m, name) for m in rest)]
    if not common:
        return "NO_LOAD"
    return _chart(
        members, "dots", metric="prices", by="bus_carrier", bus_carrier=common
    )


def whole_skip(subject: RunSubject) -> SkipReason | None:
    if subject.over_limit:
        return "TOO_MANY_MEMBERS"
    members = subject.members
    if len(members) < MIN_MEMBERS:
        return "FEW_MEMBERS"
    if not all(m.profile.solved for m in members):
        return "UNSOLVED"
    if any(m.profile.stochastic for m in members):
        return "STOCHASTIC"
    return None
