"""The definition classes of the context graph, for nodes, their edges and their fields.

Every model is frozen, forbids unknown fields and validates strictly, so a node file
with a typo, a list where a tuple belongs or a wrong type fails when it is imported.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from enum import StrEnum
from types import UnionType
from typing import Any, ClassVar, NamedTuple, Union, get_args, get_origin

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)

from contextgraph.facts import Facts
from contextgraph.view import StepView

_CONFIG = ConfigDict(
    frozen=True, extra="forbid", strict=True, arbitrary_types_allowed=True
)

Condition = Callable[[StepView, Facts], bool]
"""An edge condition, a function over the step's view and the node's declared facts."""


class Fields(BaseModel):
    """The base of the fields a node accepts or reports."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)


type Handle[R: Fields] = str
"""The id of a non-blocking call whose report has shape `R`, passed on by a handover."""


class HandleField(NamedTuple):
    """The report shape of a handle field, and whether it holds a tuple of handles."""

    shape: type[Fields]
    many: bool


def handle_fields(model: type[Fields] | None) -> dict[str, HandleField]:
    """Map each handle field to its report shape and whether it holds many.

    A field is `Handle[R]`, `tuple[Handle[R], ...]`, or either one `| None`.
    Raise TypeError for a `Handle` in any other container, such as
    `list[Handle[R]]`, which a handover could not pass on.
    """
    if model is None:
        return {}
    found: dict[str, HandleField] = {}
    for name, info in model.model_fields.items():
        stack = [info.annotation]
        while stack:
            arg = stack.pop()
            if get_origin(arg) is Handle:
                (shape,) = get_args(arg)
                found[name] = HandleField(shape, many=False)
            elif _handle_tuple(arg):
                (inner, _) = get_args(arg)
                (shape,) = get_args(inner)
                found[name] = HandleField(shape, many=True)
            elif get_origin(arg) in (Union, UnionType):
                stack.extend(get_args(arg))
            elif _holds_handle(arg):
                where = f"field {name!r} of {model.__name__}"
                msg = f"{where} has a Handle inside a container"
                raise TypeError(msg)
    return found


def _handle_tuple(annotation: object) -> bool:
    """Tell whether the annotation is `tuple[Handle[R], ...]`."""
    args = get_args(annotation)
    return (
        get_origin(annotation) is tuple
        and args[1:] == (Ellipsis,)
        and get_origin(args[0]) is Handle
    )


def _holds_handle(annotation: object) -> bool:
    return any(
        get_origin(arg) is Handle or _holds_handle(arg) for arg in get_args(annotation)
    )


class Tier(StrEnum):
    """How capable a model an interactive or autonomous node asks for."""

    FAST = "fast"
    STANDARD = "standard"
    FRONTIER = "frontier"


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
    """A side-branch edge to `target`, a blocking one holds the spawner's `next`.

    `report` is the shape every report ending the side branch has.
    """

    model_config = _CONFIG

    target: str
    blocking: bool
    report: type[Fields]
    when: Condition | None = None

    def __init__(
        self,
        target: str,
        /,
        *,
        blocking: bool,
        report: type[Fields],
        when: Condition | None = None,
    ) -> None:
        super().__init__(target=target, blocking=blocking, report=report, when=when)


def _unique(values: tuple[str, ...], what: str) -> tuple[str, ...]:
    duplicates = sorted(v for v, n in Counter(values).items() if n > 1)
    if duplicates:
        msg = f"duplicate {what}: {', '.join(duplicates)}"
        raise ValueError(msg)
    return values


class Node(BaseModel):
    """A base context, who works with which tools, and where the work may go next.

    `report` is None when the node may not end a side branch. `tools` is opaque.
    `description` tells a spawner's model what the node is for, as a spawn target.
    `title` is shown to the user, never to the model.
    """

    model_config = _CONFIG

    kind: ClassVar[NodeKind]

    id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    title: str | None = None
    entry: bool = False
    accepts: type[Fields] | None = None
    facts: tuple[str, ...] = ()
    writes: tuple[str, ...] = ()
    tools: tuple[Any, ...] = ()
    next: tuple[Next, ...] = ()
    spawn: tuple[Spawn, ...] = ()
    report: type[Fields] | None = None
    description: str = ""

    @model_validator(mode="before")
    @classmethod
    def _concrete(cls, data: object) -> object:
        if not hasattr(cls, "kind"):
            msg = f"{cls.__name__} is abstract, build an Interactive, Autonomous or Job"
            raise ValueError(msg)
        return data

    @field_validator("accepts", "report")
    @classmethod
    def _plain_handles(
        cls, model: type[Fields] | None, info: ValidationInfo
    ) -> type[Fields] | None:
        try:
            handles = handle_fields(model)
        except TypeError as exc:
            raise ValueError(str(exc)) from exc
        if info.field_name == "report" and handles:
            names = ", ".join(sorted(handles))
            msg = f"report cannot carry handle {names}, only a next handover passes one"
            raise ValueError(msg)
        return model

    @field_validator("writes")
    @classmethod
    def _unique_keys(cls, keys: tuple[str, ...]) -> tuple[str, ...]:
        return _unique(keys, "written key")

    @field_validator("facts")
    @classmethod
    def _fact_names(cls, names: tuple[str, ...]) -> tuple[str, ...]:
        for name in names:
            if not re.fullmatch(r"[a-z][a-z0-9_]*", name):
                msg = f"fact name {name!r} must match [a-z][a-z0-9_]*"
                raise ValueError(msg)
        return _unique(names, "fact")

    @field_validator("next", "spawn")
    @classmethod
    def _unique_targets[E: (Next, Spawn)](cls, edges: tuple[E, ...]) -> tuple[E, ...]:
        _unique(tuple(edge.target for edge in edges), "edge target")
        return edges


class Interactive(Node):
    """A model working together with the user."""

    kind: ClassVar[NodeKind] = NodeKind.INTERACTIVE
    tier: Tier = Tier.STANDARD


class Autonomous(Node):
    """A model working alone."""

    kind: ClassVar[NodeKind] = NodeKind.AUTONOMOUS
    tier: Tier = Tier.STANDARD


class Job(Node):
    """Code or compute, no model."""

    kind: ClassVar[NodeKind] = NodeKind.JOB
    run: Any = None
    """An opaque reference to the job's code, stored by the engine and never called."""
