"""Pure path logic of declared branching: points, answers, budget, names.

A branch is a modelled user choice at a decision point of a study interview.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Literal, get_args

from pydantic import BaseModel, Field

from console.evals.personas import BranchAnswer, Expect
from console.evals.sim import Closure

if TYPE_CHECKING:
    from collections.abc import Sequence

    from console.evals.personas import Branch, Persona

PointKind = Literal["ask", "plan", "closure"]
NodeState = Literal["leaf", "cut", "infra"]

# The closures `all` expands to; `scripted` joins when the persona has a followup.
CLOSURE_NAMES: tuple[Closure, ...] = get_args(Closure)
CLOSURE_SCRIPTED: Closure = "scripted"
CLOSURE_ALL: tuple[Closure, ...] = tuple(
    c for c in CLOSURE_NAMES if c != CLOSURE_SCRIPTED
)

ID_MAX_LEN = 24
_ASK_RE = re.compile(r"^ask:(\S+)$")
_NON_SLUG_RE = re.compile(r"[^a-z0-9]+")


def parse_point(point: str) -> tuple[PointKind, str | None]:
    """Split a point into its kind and, for an ask card, the question key."""
    if point == "plan":
        return "plan", None
    if point == "closure":
        return "closure", None
    if match := _ASK_RE.match(point):
        return "ask", match.group(1)
    msg = f"branch point must be ask:<key>, plan or closure, got {point!r}"
    raise ValueError(msg)


def slugify(value: str) -> str:
    """Return a slug of `value`, truncated to `ID_MAX_LEN`.

    Returns `answer` when nothing is left.
    """
    slug = _NON_SLUG_RE.sub("-", value.lower()).strip("-")[:ID_MAX_LEN].strip("-")
    return slug or "answer"


def assign_ids(answers: Sequence[str | BranchAnswer]) -> list[BranchAnswer]:
    """Turn declared answers into `BranchAnswer`s with a unique id each.

    An explicit id must be unique, a missing one is the value's slug.
    """
    parsed = [
        a if isinstance(a, BranchAnswer) else BranchAnswer(value=a) for a in answers
    ]
    used: set[str] = set()
    for answer in parsed:
        if answer.id is None:
            continue
        if answer.id in used:
            msg = f"answer ids must be unique per point, {answer.id!r} repeats"
            raise ValueError(msg)
        used.add(answer.id)
    out: list[BranchAnswer] = []
    for index, answer in enumerate(parsed):
        if answer.id is None:
            slug = slugify(answer.value)
            candidate, bump = slug, index
            while candidate in used:
                candidate = f"{slug}-{bump}"
                bump += 1
            used.add(candidate)
            answer = answer.model_copy(update={"id": candidate})  # noqa: PLW2901
        out.append(answer)
    return out


def resolve_answers(
    branch: Branch, options: Sequence[str], *, followup: bool = False
) -> list[BranchAnswer]:
    """Return the answers a branch tries, `all` expanded.

    `options` are an ask card's choice option values; `followup` says whether
    the persona scripts a late stage (it adds `scripted` to a closure's `all`).
    """
    if branch.answers != "all":
        return assign_ids(branch.answers)
    kind, _ = parse_point(branch.point)
    if kind == "ask":
        return assign_ids(list(options))
    if kind == "closure":
        names = [*CLOSURE_ALL, CLOSURE_SCRIPTED] if followup else list(CLOSURE_ALL)
        return assign_ids(names)
    msg = "`all` does not apply to the plan point"
    raise ValueError(msg)


def split_budget(budget: int, n: int) -> list[int]:
    """Split `budget` evenly over `n` answers, the remainder to the first ones."""
    base, extra = divmod(budget, n)
    return [base + (1 if i < extra else 0) for i in range(n)]


class BranchStep(BaseModel):
    """One answer taken at one point on a path."""

    point: str
    answer: BranchAnswer


class BranchNode(BaseModel):
    """One answer in a persona's branch tree.

    `state` is `leaf` for an interview that ran, `cut` for an answer the
    budget dropped, `infra` for a path that could not fork or never reached
    its point. `reason` says why a `cut` or `infra` node is one.
    """

    point: str
    answer: str
    state: NodeState
    name: str | None = None
    reason: str | None = None
    children: list[BranchNode] = Field(default_factory=list)


def path_id(path: Sequence[BranchStep]) -> str:
    """Return the answer ids of a path joined by `+`; empty for the trunk."""
    return "+".join(step.answer.id or "" for step in path)


def _with_path(base: str, path: Sequence[BranchStep]) -> str:
    return f"{base}+{path_id(path)}" if path else base


def leaf_name(trunk_name: str, path: Sequence[BranchStep]) -> str:
    """Return the interview name of a leaf: the trunk's name plus the path."""
    return _with_path(trunk_name, path)


def case_name(key: str, path: Sequence[BranchStep]) -> str:
    """Return the case name of a leaf: the persona key plus the path."""
    return _with_path(key, path)


def leaf_expect(persona: Persona, path: Sequence[BranchStep]) -> Expect:
    """Return the persona's `expect`.

    Each answer's own set fields are applied along the path.
    """
    expect = persona.expect
    for step in path:
        if step.answer.expect is not None:
            update = step.answer.expect.model_dump(exclude_unset=True)
            expect = expect.model_copy(update=update)
    return expect
