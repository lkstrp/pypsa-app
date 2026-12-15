"""The context graph, its nodes, their edges, and the checks a graph passes at boot.

It imports nothing from the app and nothing from pydantic-ai, so it stays standalone.
"""

from contextgraph.errors import GraphError, Rule, Violation
from contextgraph.graph import Graph, load_graph
from contextgraph.nodes import (
    Autonomous,
    Condition,
    Fields,
    Interactive,
    Job,
    Next,
    Node,
    NodeKind,
    Spawn,
)

__all__ = [
    "Autonomous",
    "Condition",
    "Fields",
    "Graph",
    "GraphError",
    "Interactive",
    "Job",
    "Next",
    "Node",
    "NodeKind",
    "Rule",
    "Spawn",
    "Violation",
    "load_graph",
]
