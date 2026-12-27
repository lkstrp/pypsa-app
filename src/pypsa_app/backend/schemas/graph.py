"""The wire shape of the assistant's context graph."""

from typing import Literal

from pydantic import BaseModel


class GraphFieldModel(BaseModel):
    """A fields model a node accepts or reports, by name."""

    name: str
    fields: list[str]


class GraphNodeDefinition(BaseModel):
    """One node as declared, `model` being what it resolves to right now."""

    id: str
    kind: Literal["interactive", "autonomous", "job"]
    entry: bool
    title: str | None
    description: str
    tier: str | None
    model: str | None
    accepts: GraphFieldModel | None
    report: GraphFieldModel | None
    facts: list[str]
    writes: list[str]
    tools: list[str]
    prose: str | None


class GraphEdgeDefinition(BaseModel):
    """One edge, `blocking` being None on a `next` edge."""

    source: str
    target: str
    type: Literal["next", "spawn"]
    condition: str | None
    blocking: bool | None


class GraphDefinition(BaseModel):
    """The loaded graph. `hash` leaves out each node's `model`."""

    hash: str
    nodes: list[GraphNodeDefinition]
    edges: list[GraphEdgeDefinition]
