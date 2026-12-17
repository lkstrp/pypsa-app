"""The branch driver: one trunk interview, forked at each declared point.

The driver forks the session once per answer the budget allows and runs the
children one after the other. What cannot run is recorded as `infra`, never
skipped. Each leaf goes to `on_leaf` as it ends, so a later failure loses none.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from uuid import UUID

import httpx

from console.client import AppError
from console.evals.branching import (
    BranchNode,
    BranchStep,
    leaf_name,
    resolve_answers,
    split_budget,
)
from console.evals.interview import PointWatch, Reached

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence

    from console.evals.interview import Interview
    from console.evals.outcome import Outcome
    from console.evals.personas import Branch, BranchAnswer, Persona

CUT_REASON = "cut by the branch budget"
ROOT_POINT = "trunk"


@dataclass
class BranchRun:
    """The leaves a persona's branching produced, in depth-first order, and the tree.

    The root node is the trunk, a node without children is a leaf, and a
    trunk that never branched is the root as a leaf.
    """

    leaves: list[tuple[Interview, Outcome]] = field(default_factory=list)
    tree: BranchNode = field(
        default_factory=lambda: BranchNode(point=ROOT_POINT, answer="", state="leaf")
    )


@dataclass
class _Walk:
    leaves: list[tuple[Interview, Outcome]]
    children: list[BranchNode]


async def run_tree(
    trunk: Interview,
    persona: Persona,
    budget: int,
    *,
    on_leaf: Callable[[Interview, Outcome], Awaitable[None]] | None = None,
    stop: Callable[[], str | None] | None = None,
    logger: Callable[[str], Callable[[str], None]] | None = None,
) -> BranchRun:
    """Drive `trunk` and every branch of `persona` within `budget` leaves.

    `on_leaf` gets each leaf as it ends. `stop` is asked before each forked
    child runs, and a reason ends that child as `budget` instead. `logger`
    gives a leaf its own log by name, else a leaf logs through its parent.
    """
    driver = _Driver(trunk, persona, on_leaf, stop, logger)
    walk = await driver.advance(
        trunk,
        [],
        frozenset(b.point for b in persona.branches),
        budget,
        root=True,
    )
    root = BranchNode(point=ROOT_POINT, answer="", state="leaf", children=walk.children)
    if not walk.children:
        root = _leaf_node(root, *walk.leaves[0])
    return BranchRun(leaves=driver.leaves, tree=root)


def _leaf_node(node: BranchNode, interview: Interview, outcome: Outcome) -> BranchNode:
    infra = outcome.status == "infra"
    return node.model_copy(
        update={
            "state": "infra" if infra else "leaf",
            "name": interview.name,
            "reason": outcome.error if outcome.status in ("infra", "budget") else None,
        }
    )


class _Driver:
    def __init__(
        self,
        trunk: Interview,
        persona: Persona,
        on_leaf: Callable[[Interview, Outcome], Awaitable[None]] | None,
        stop: Callable[[], str | None] | None,
        logger: Callable[[str], Callable[[str], None]] | None,
    ) -> None:
        self.trunk_name = trunk.name
        self.persona = persona
        self.branches = {b.point: b for b in persona.branches}
        self.order = [b.point for b in persona.branches]
        self.on_leaf = on_leaf
        self.stop = stop
        self.logger = logger
        self.leaves: list[tuple[Interview, Outcome]] = []

    async def _emit(self, interview: Interview, outcome: Outcome) -> _Walk:
        """Record a finished leaf and hand it to `on_leaf`."""
        self.leaves.append((interview, outcome))
        if self.on_leaf is not None:
            await self.on_leaf(interview, outcome)
        return _Walk([(interview, outcome)], [])

    async def advance(
        self,
        interview: Interview,
        path: list[BranchStep],
        remaining: frozenset[str],
        budget: int,
        *,
        root: bool = False,
    ) -> _Walk:
        """Run `interview` to its next declared point or its end.

        Returns the leaves under it and the child nodes of its decision (none
        when the interview itself is the leaf).
        """
        result = await interview.drive(PointWatch(remaining))
        if not isinstance(result, Reached):
            return await self._emit(interview, self._ended(result, path, remaining))
        branch = self.branches[result.point]
        answers, problem = self._answers(branch, result)
        if problem is not None:
            outcome = await interview.abandon(problem)
            return await self._emit(interview, self._with_path(outcome, path))
        left = remaining - {result.point}
        if budget == 1 and not root:
            walk = await self._in_place(interview, path, left, branch, answers[0])
            cut = [
                BranchNode(
                    point=branch.point,
                    answer=answer.id or "",
                    state="cut",
                    reason=CUT_REASON,
                )
                for answer in answers[1:]
            ]
            return _Walk(walk.leaves, [*walk.children, *cut])
        return await self._fork_all(
            interview, result, path, left, branch, answers, budget
        )

    def _answers(
        self, branch: Branch, reached: Reached
    ) -> tuple[list[BranchAnswer], str | None]:
        options: list[str] = []
        if reached.point.startswith("ask:"):
            key = reached.point.removeprefix("ask:")
            card = next(a for a in reached.asks if a.key == key)
            if branch.answers == "all" and card.kind != "choice":
                return [], (
                    f"`all` needs a choice card, {reached.point} is a "
                    f"{card.kind} question"
                )
            options = list(card.options)
        return resolve_answers(
            branch, options, followup=bool(self.persona.followup)
        ), None

    def _ended(
        self,
        result: Outcome,
        path: Sequence[BranchStep],
        remaining: frozenset[str],
    ) -> Outcome:
        """Return a finished run as a leaf.

        Its path set, infra when a point was missed.
        """
        outcome = self._with_path(result, path)
        missed = [p for p in self.order if p in remaining]
        if not missed:
            return outcome
        reason = f"decision point {missed[0]} never reached (run ended {result.status})"
        if result.error:
            reason = f"{reason}: {result.error}"
        return outcome.model_copy(
            update={"status": "infra", "error": reason, "passed": None}
        )

    @staticmethod
    def _with_path(outcome: Outcome, path: Sequence[BranchStep]) -> Outcome:
        return outcome.model_copy(update={"branch_path": list(path)})

    def _step(self, branch: Branch, answer: BranchAnswer) -> BranchStep:
        return BranchStep(point=branch.point, answer=answer)

    async def _in_place(
        self,
        interview: Interview,
        path: list[BranchStep],
        remaining: frozenset[str],
        branch: Branch,
        answer: BranchAnswer,
    ) -> _Walk:
        step = self._step(branch, answer)
        taken = [*path, step]
        interview.name = leaf_name(self.trunk_name, taken)
        if self.logger is not None:
            interview.log = self.logger(interview.name)
        interview.apply(step)
        walk = await self.advance(interview, taken, remaining, 1)
        node = BranchNode(
            point=branch.point,
            answer=answer.id or "",
            state="leaf",
            children=walk.children,
        )
        if not walk.children:
            node = _leaf_node(node, *walk.leaves[0])
        return _Walk(walk.leaves, [node])

    async def _fork_all(
        self,
        interview: Interview,
        reached: Reached,
        path: list[BranchStep],
        remaining: frozenset[str],
        branch: Branch,
        answers: list[BranchAnswer],
        budget: int,
    ) -> _Walk:
        shares = split_budget(budget, len(answers))
        # Every fork happens before any child runs, while the parent is idle.
        forks: list[Interview | tuple[Interview, Outcome] | None] = []
        for answer, share in zip(answers, shares, strict=True):
            if share == 0:
                forks.append(None)
                continue
            forks.append(await self._fork(interview, reached, path, branch, answer))
        await self._share(interview, forks)
        leaves: list[tuple[Interview, Outcome]] = []
        nodes: list[BranchNode] = []
        for answer, share, forked in zip(answers, shares, forks, strict=True):
            node = BranchNode(point=branch.point, answer=answer.id or "", state="cut")
            if forked is None:
                nodes.append(node.model_copy(update={"reason": CUT_REASON}))
                continue
            step = self._step(branch, answer)
            if isinstance(forked, tuple):
                await self._emit(*forked)
                leaves.append(forked)
                nodes.append(_leaf_node(node, *forked))
                continue
            reason = self.stop() if self.stop is not None else None
            if reason is not None:
                outcome = await forked.abandon(reason, status="budget")
                ended = (forked, self._with_path(outcome, [*path, step]))
                await self._emit(*ended)
                leaves.append(ended)
                nodes.append(_leaf_node(node, *ended))
                continue
            walk = await self.advance(forked, [*path, step], remaining, share)
            leaves.extend(walk.leaves)
            if walk.children:
                nodes.append(
                    node.model_copy(update={"state": "leaf", "children": walk.children})
                )
            else:
                nodes.append(_leaf_node(node, *walk.leaves[0]))
        return _Walk(leaves, nodes)

    @staticmethod
    async def _share(
        parent: Interview,
        forks: Sequence[Interview | tuple[Interview, Outcome] | None],
    ) -> None:
        """Charge the parent's prefix to one child.

        That child is the first on a forked session, else the first at all. The
        others carry it as shared spend.
        """
        children = [f[0] if isinstance(f, tuple) else f for f in forks if f is not None]
        if len(children) <= 1:
            return
        on_session = [c for c in children if c.session_id is not None]
        payer = (on_session or children)[0]
        snapshot = await parent.spend()
        for child in children:
            if child is not payer:
                child.shared = snapshot

    async def _fork(
        self,
        interview: Interview,
        reached: Reached,
        path: list[BranchStep],
        branch: Branch,
        answer: BranchAnswer,
    ) -> Interview | tuple[Interview, Outcome]:
        """Return the child on a forked session.

        Returns an infra leaf when the fork fails.
        """
        step = self._step(branch, answer)
        name = leaf_name(self.trunk_name, [*path, step])
        log = self.logger(name) if self.logger is not None else None
        session_id = interview.session_id
        if session_id is None:
            msg = f"cannot fork at {branch.point}: the interview has no session"
            raise TypeError(msg)
        try:
            body = await interview.client.fork_session(session_id, reached.message_id)
            return interview.fork(
                step,
                UUID(str(body["session"]["id"])),
                UUID(str(body["project"]["id"])),
                name,
                log,
            )
        except (AppError, httpx.HTTPError) as exc:
            child = interview.fork(step, None, None, name, log)
            outcome = await child.abandon(f"fork at {branch.point} failed: {exc}")
            return child, self._with_path(outcome, [*path, step])
