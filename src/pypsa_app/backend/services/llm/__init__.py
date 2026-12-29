"""The model connection and the curated catalogue, off the turn hot path.

Layers, top-down: `connection` over `catalogue` over `probe`.
"""

from pypsa_app.backend.services.llm.catalogue import (
    allowed_models,
)
from pypsa_app.backend.services.llm.connection import (
    agent_capability,
    agent_models,
    connection_settings,
    llm_settings,
    refresh_agent_models,
    resolve_connection,
    save_and_test,
    save_connection,
    save_llm_settings,
    sync_on_boot,
    test_llm_connection,
    update_agent_model,
)
from pypsa_app.backend.services.llm.tiers import node_model, warn_uncatalogued_tiers

__all__ = [
    "agent_capability",
    "agent_models",
    "allowed_models",
    "connection_settings",
    "llm_settings",
    "node_model",
    "refresh_agent_models",
    "resolve_connection",
    "save_and_test",
    "save_connection",
    "save_llm_settings",
    "sync_on_boot",
    "test_llm_connection",
    "update_agent_model",
    "warn_uncatalogued_tiers",
]
