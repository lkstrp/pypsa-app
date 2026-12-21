"""The model each node of the chat graph runs on, resolved for display."""

from __future__ import annotations

from typing import TYPE_CHECKING

from contextgraph import NodeKind
from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.services.assistant.graph import chat_graph
from pypsa_app.backend.services.llm.catalogue import allowed_models
from pypsa_app.backend.services.llm.tiers import node_model
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from pydantic import BaseModel
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession


def resolve_node_models(
    overrides: Mapping[str, str], allowed: Sequence[str]
) -> dict[str, str]:
    """Return the model per node, leaving out a job and a node with no model."""
    graph = chat_graph()
    resolved: dict[str, str] = {}
    for node_id in sorted(graph.ids):
        if graph.kind(node_id) is NodeKind.JOB:
            continue
        try:
            resolved[node_id] = node_model(
                graph.node(node_id), overrides, settings.agent.model_tiers, allowed
            )
        except UnavailableError:
            continue
    return resolved


def node_models(db: Session, overrides: Mapping[str, str]) -> dict[str, str]:
    """Return the model per node for a session's `overrides`."""
    return resolve_node_models(overrides, allowed_models(db))


def summaries[S: BaseModel](
    db: Session, sessions: Sequence[AgentSession], cls: type[S]
) -> list[S]:
    """Return `sessions` as `cls` rows, each carrying its resolved `node_models`."""
    allowed = allowed_models(db)
    return [
        cls.model_validate(
            {
                **{f: getattr(s, f) for f in cls.model_fields if f != "node_models"},
                "node_models": resolve_node_models(s.model_overrides, allowed),
            }
        )
        for s in sessions
    ]
