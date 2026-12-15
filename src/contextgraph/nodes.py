"""The definition classes of the context graph, for nodes, their edges and their fields.

Every model is frozen, forbids unknown fields and validates strictly, so a node file
with a typo, a list where a tuple belongs or a wrong type fails when it is imported.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping
from enum import StrEnum
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_CONFIG = ConfigDict(
    frozen=True, extra="forbid", strict=True, arbitrary_types_allowed=True
)

Condition = Callable[[Mapping[str, object]], bool]
"""An edge condition, a function over the branch scope."""


class Fields(BaseModel):
    """The base of the fields a node accepts or reports."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)


class NodeKind(StrEnum):
    INTERACTIVE = "interactive"
    AUTONOMOUS = "autonomous"
    JOB = "job"


class Next(BaseModel):
    """A handover edge to `target`, available while `when` holds."""

    model_config = _CONFIG

    target: str
    when: Condition | None = None

    def __init__(self, target: str, /, *, when: Condition | None = None) -> None:
        super().__init__(target=target, when=when)


class Spawn(BaseModel):
    """A side-branch edge to `target`, a blocking one holds the spawner's `next`."""

    model_config = _CONFIG

    target: str
    blocking: bool
    when: Condition | None = None

    def __init__(
        self, target: str, /, *, blocking: bool, when: Condition | None = None
    ) -> None:
        super().__init__(target=target, blocking=blocking, when=when)


def _unique(values: tuple[str, ...], what: str) -> tuple[str, ...]:
    duplicates = sorted(v for v, n in Counter(values).items() if n > 1)
    if duplicates:
        msg = f"duplicate {what}: {', '.join(duplicates)}"
        raise ValueError(msg)
    return values


class Node(BaseModel):
    """A base context, who works with which tools, and where the work may go next.

    `report` is None when the node may not end a side branch. `tools` is opaque.
    """

    model_config = _CONFIG

    kind: ClassVar[NodeKind]

    id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    entry: bool = False
    accepts: type[Fields] | None = None
    reads: tuple[str, ...] = ()
    writes: tuple[str, ...] = ()
    tools: tuple[Any, ...] = ()
    next: tuple[Next, ...] = ()
    spawn: tuple[Spawn, ...] = ()
    report: type[Fields] | None = None

    @model_validator(mode="before")
    @classmethod
    def _concrete(cls, data: object) -> object:
        if not hasattr(cls, "kind"):
            msg = f"{cls.__name__} is abstract, build an Interactive, Autonomous or Job"
            raise ValueError(msg)
        return data

    @field_validator("reads", "writes")
    @classmethod
    def _unique_keys(cls, keys: tuple[str, ...]) -> tuple[str, ...]:
        return _unique(keys, "scope key")

    @field_validator("next", "spawn")
    @classmethod
    def _unique_targets[E: (Next, Spawn)](cls, edges: tuple[E, ...]) -> tuple[E, ...]:
        _unique(tuple(edge.target for edge in edges), "edge target")
        return edges


class Interactive(Node):
    """A model working together with the user."""

    kind: ClassVar[NodeKind] = NodeKind.INTERACTIVE


class Autonomous(Node):
    """A model working alone."""

    kind: ClassVar[NodeKind] = NodeKind.AUTONOMOUS


class Job(Node):
    """Code or compute, no model."""

    kind: ClassVar[NodeKind] = NodeKind.JOB
