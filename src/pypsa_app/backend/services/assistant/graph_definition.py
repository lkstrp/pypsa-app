"""What a loaded context graph declares, and the hash that versions it."""

from __future__ import annotations

import hashlib
import json
from functools import cache
from typing import TYPE_CHECKING

from pypsa_app.backend.schemas.graph import (
    GraphDefinition,
    GraphEdgeDefinition,
    GraphFieldModel,
    GraphNodeDefinition,
)

if TYPE_CHECKING:
    from contextgraph import Condition, Fields, Graph


def _field_model(model: type[Fields] | None) -> GraphFieldModel | None:
    if model is None:
        return None
    return GraphFieldModel(name=model.__name__, fields=list(model.model_fields))


def _condition(when: Condition | None) -> str | None:
    if when is None:
        return None
    # a callable object has no `__name__`, and its repr differs per process
    return getattr(when, "__name__", type(when).__name__)


def _node(graph: Graph, node_id: str) -> GraphNodeDefinition:
    node = graph.node(node_id)
    tier = getattr(node, "tier", None)
    return GraphNodeDefinition(
        id=node.id,
        kind=node.kind.value,
        entry=node.entry,
        title=node.title,
        description=node.description,
        tier=None if tier is None else tier.value,
        model=None,
        accepts=_field_model(node.accepts),
        report=_field_model(node.report),
        facts=list(node.facts),
        writes=list(node.writes),
        tools=list(node.tools),
        prose=graph.prose(node_id),
    )


def _edges(graph: Graph, source: str) -> list[GraphEdgeDefinition]:
    handovers = [
        GraphEdgeDefinition(
            source=source,
            target=edge.target,
            type="next",
            condition=_condition(edge.when),
            blocking=None,
        )
        for edge in graph.next_edges(source)
    ]
    calls = [
        GraphEdgeDefinition(
            source=source,
            target=edge.target,
            type="spawn",
            condition=_condition(edge.when),
            blocking=edge.blocking,
        )
        for edge in graph.spawn_edges(source)
    ]
    return handovers + calls


@cache
def graph_hash(graph: Graph) -> str:
    """Return the hash of `graph`, equal in every process for unchanged files."""
    ids = sorted(graph.ids)
    declared = {
        "nodes": [
            _node(graph, node_id).model_dump(exclude={"model"}) for node_id in ids
        ],
        "edges": [e.model_dump() for node_id in ids for e in _edges(graph, node_id)],
        # an edited condition body changes no declaration, only the files
        "digest": graph.digest,
    }
    canonical = json.dumps(declared, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def describe_graph(graph: Graph) -> GraphDefinition:
    """Return `graph` as served, each node's `model` left None."""
    ids = sorted(graph.ids)
    return GraphDefinition(
        hash=graph_hash(graph),
        nodes=[_node(graph, node_id) for node_id in ids],
        edges=[edge for node_id in ids for edge in _edges(graph, node_id)],
    )
