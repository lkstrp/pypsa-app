"""Resolve the model a graph node runs on from its tier, and check the tier map."""

import logging
from collections.abc import Mapping, Sequence

from contextgraph import Node, Tier
from pypsa_app.backend.errors import UnavailableError

logger = logging.getLogger(__name__)


def node_model(
    node: Node,
    overrides: Mapping[str, str],
    tiers: Mapping[Tier, str],
    allowed: Sequence[str],
) -> str:
    """Return the model id `node` runs on.

    The session override for the node wins while the catalogue still holds it,
    then the node's tier in `tiers`, then the first catalogue id while the tier is
    unmapped. A stale override degrades to the tier, since nothing can remap it.
    A tier model outside `allowed` raises `UnavailableError`.
    """
    tier = getattr(node, "tier", Tier.STANDARD)
    override = overrides.get(node.id)
    if override is not None and override in allowed:
        return override
    model = tiers.get(tier) or (allowed[0] if allowed else "")
    if model not in allowed:
        msg = (
            f"Model {model} for node {node.id} is not in the catalogue. "
            f"Ask an admin to remap tier {tier.value}."
        )
        raise UnavailableError(msg)
    return model


def warn_uncatalogued_tiers(tiers: Mapping[Tier, str], allowed: Sequence[str]) -> None:
    """Log each tier mapped to a model outside `allowed`."""
    for tier, model in tiers.items():
        if model not in allowed:
            logger.warning(
                "agent.model_tiers maps tier %s to model %s, "
                "which is not in the catalogue",
                tier.value,
                model,
            )
