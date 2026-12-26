"""The session engine: it applies one checked change at a time to a stored state.

Every `Session` method loads the state, applies one change and saves it, so nothing is
kept in memory between calls.
"""

from __future__ import annotations

import copy
import math
import uuid
from types import MappingProxyType
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from contextgraph.errors import Refusal, Refused
from contextgraph.facts import Facts
from contextgraph.nodes import NodeKind, handle_fields
from contextgraph.state import (
    Branch,
    Outcome,
    Received,
    Report,
    SessionState,
    Step,
    StepStatus,
    Via,
    WaitFor,
)
from contextgraph.threads import InMemoryThreads
from contextgraph.view import CallStatus, CallView, StepView

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from contextgraph.facts import FactProvider
    from contextgraph.graph import Graph
    from contextgraph.nodes import Fields, Next, Node, Spawn
    from contextgraph.store import SessionStore
    from contextgraph.threads import ThreadStore

MAIN = "main"


class Available(BaseModel):
    """What a step may do right now, as target node ids."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    next: tuple[str, ...]
    spawn: tuple[str, ...]
    can_report: bool


# Pure transitions that refuse before changing anything, so a refusal saves nothing.


def _current_step(state: SessionState, branch: Branch) -> Step:
    return state.steps[branch.step_ids[-1]]


def _with_step(state: SessionState, step: Step) -> SessionState:
    return state.model_copy(update={"steps": {**state.steps, step.id: step}})


def _with_branch(state: SessionState, branch: Branch) -> SessionState:
    return state.model_copy(update={"branches": {**state.branches, branch.id: branch}})


def _created(branch: Branch) -> int:
    """Return the branch's place in creation order, from its counter-issued id.

    Order never comes from the mapping, as a store may reorder JSON object keys.
    """
    return 0 if branch.id == MAIN else int(branch.id.removeprefix("b"))


def _open_blocking_children(state: SessionState, step_id: str) -> list[Branch]:
    """Return the open blocking branches spawned by the step, oldest first."""
    children = (
        b
        for b in state.branches.values()
        if b.spawning_step_id == step_id and b.blocking and b.report is None
    )
    return sorted(children, key=_created)


def _held_open(state: SessionState, step_id: str) -> list[Branch]:
    """Return the open branches whose report lands on the step, oldest first."""
    held = (
        b
        for b in state.branches.values()
        if b.holder_id == step_id and b.report is None
    )
    return sorted(held, key=_created)


def _refuse_handles(
    model: type[Fields] | None, fields: dict[str, JsonValue], what: str
) -> None:
    for name in handle_fields(model):
        if fields.get(name) not in (None, []):
            msg = f"{what} cannot pass handle {name!r}, only a next handover does"
            raise Refused(Refusal.HANDLE_MISMATCH, msg)


def _open_children(state: SessionState, branch_id: str) -> list[Branch]:
    """Return the open branches under the branch, oldest first."""
    children = (
        b
        for b in state.branches.values()
        if b.parent_id == branch_id and b.report is None
    )
    return sorted(children, key=_created)


def _view(state: SessionState, step_id: str) -> StepView:
    """Build the step's view from deep copies, so a reader cannot change the state."""
    step = state.steps[step_id]
    calls: dict[str, CallView] = {}
    mine = (
        b
        for b in state.branches.values()
        if step_id in (b.spawning_step_id, b.holder_id)
    )
    for branch in sorted(mine, key=_created):  # the newest call to a callee wins
        report = branch.report
        status = (
            CallStatus.PENDING if report is None else CallStatus(report.outcome.value)
        )
        fields = report.fields if report and report.outcome is Outcome.DONE else {}
        callee = state.steps[branch.step_ids[0]].node_id
        calls[callee] = CallView(
            handle=branch.id,
            status=status,
            fields=MappingProxyType(copy.deepcopy(fields)),
        )
    return StepView(
        received=MappingProxyType(copy.deepcopy(step.received.fields)),
        values=MappingProxyType(copy.deepcopy(step.values)),
        calls=MappingProxyType(calls),
    )


def _open_step(
    state: SessionState, branch_id: str, node_id: str, received: Received
) -> tuple[SessionState, str]:
    step_id, state = state.issue_step_id()
    step = Step(
        id=step_id,
        branch_id=branch_id,
        node_id=node_id,
        status=StepStatus.ACTIVE,
        wait=None,
        received=received,
        events=(),
        reports=(),
        values={},
    )
    state = _with_step(state, step)
    branch = state.branches[branch_id]
    branch = branch.model_copy(update={"step_ids": (*branch.step_ids, step_id)})
    return _with_branch(state, branch), step_id


def _first_step(
    session_id: str | None, node_id: str, received: Received
) -> tuple[SessionState, str]:
    """Return a fresh state whose main branch opens on `node_id`, and its step id."""
    state = SessionState(
        session_id=session_id or uuid.uuid4().hex,
        branches={},
        steps={},
    )
    branch_id, state = state.issue_branch_id()
    state = _with_branch(
        state,
        Branch(
            id=branch_id,
            parent_id=None,
            spawning_step_id=None,
            holder_id=None,
            blocking=True,
            step_ids=(),
            report=None,
        ),
    )
    return _open_step(state, branch_id, node_id, received)


def _close_step(state: SessionState, step_id: str) -> SessionState:
    step = state.steps[step_id].model_copy(
        update={"status": StepStatus.CLOSED, "wait": None}
    )
    return _with_step(state, step)


def _deliver_report(branch: Branch) -> str:
    """Return the id of the step a branch's report lands on, its holder."""
    assert branch.holder_id is not None  # noqa: S101 - only main has none
    return branch.holder_id


def close_branch(
    state: SessionState,
    branch_id: str,
    outcome: Outcome,
    fields: dict[str, JsonValue],
    note: str | None,
) -> tuple[SessionState, str]:
    """End a branch, cancelling open descendants first, and return the reported step id.

    The report lands on the branch's holder: the spawning step, or for a non-blocking
    call the step it was last handed on to.
    """
    *descendants, _ = _open_subtree_post_order(state, branch_id)
    for child_id in descendants:
        state, _ = _end_branch(state, child_id, Outcome.CANCELLED, {}, None)
    return _end_branch(state, branch_id, outcome, fields, note)


def _open_subtree_post_order(state: SessionState, branch_id: str) -> list[str]:
    """Return the branch and its open descendants, each after its own descendants.

    An explicit stack, as the tree may be deeper than the recursion limit.
    """
    order: list[str] = []
    stack = [(branch_id, False)]
    while stack:
        current, expanded = stack.pop()
        if expanded:
            order.append(current)
            continue
        stack.append((current, True))
        children = _open_children(state, current)
        stack.extend((child.id, False) for child in reversed(children))
    return order


def _end_branch(
    state: SessionState,
    branch_id: str,
    outcome: Outcome,
    fields: dict[str, JsonValue],
    note: str | None,
) -> tuple[SessionState, str]:
    """End one branch whose descendants are closed, and deliver its report."""
    branch = state.branches[branch_id]
    step = _current_step(state, branch)
    report = Report(
        branch_id=branch_id,
        outcome=outcome,
        fields=fields,
        note=note,
        step_id=step.id,
    )
    state = _close_step(state, step.id)
    state = _with_branch(state, branch.model_copy(update={"report": report}))
    target_id = _deliver_report(branch)
    target = state.steps[target_id]
    update: dict[str, object] = {"reports": (*target.reports, report)}
    if target.status is StepStatus.WAITING and target.wait is WaitFor.BRANCH:
        update |= {"status": StepStatus.ACTIVE, "wait": None}
    return _with_step(state, target.model_copy(update=update)), target_id


def _require_finite(value: object, what: str) -> None:
    """Refuse NaN and infinities anywhere in the value, as JSON cannot hold them."""
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, float) and not math.isfinite(item):
            raise Refused(Refusal.NON_FINITE, f"{what} holds {item}")
        if isinstance(item, dict):
            stack.extend(item.values())
        elif isinstance(item, (list, tuple, set, frozenset)):
            stack.extend(item)


def _check_fields(
    model: type[Fields] | None, fields: Mapping[str, object] | None, what: str
) -> dict[str, JsonValue]:
    given = dict(fields or {})
    if model is None:
        if given:
            raise Refused(Refusal.FIELDS_MISMATCH, f"{what} takes no fields")
        return {}
    try:
        validated = model.model_validate(given)
    except ValidationError as exc:
        raise Refused(Refusal.FIELDS_MISMATCH, f"{what}: {exc}") from exc
    # The JSON dump turns infinities to null, so check before it.
    _require_finite(validated.model_dump(), what)
    return validated.model_dump(mode="json")


class Session:
    """A handle on one stored session."""

    def __init__(
        self,
        graph: Graph,
        store: SessionStore,
        session_id: str,
        threads: ThreadStore,
        facts: FactProvider | None = None,
    ) -> None:
        self._graph = graph
        self._store = store
        self._id = session_id
        self._facts = facts
        self._threads = threads

    @property
    def id(self) -> str:
        return self._id

    @property
    def state(self) -> SessionState:
        return self._store.load(self._id)

    def thread(self, step_id: str) -> tuple[JsonValue, ...]:
        """Return the step's thread, empty for a step with no entries."""
        return self._threads.thread(self._id, step_id)

    def step(self, step_id: str) -> Step:
        """Return the step, or `KeyError` for an unknown id."""
        return self.state.steps[step_id]

    def branch(self, branch_id: str) -> Branch:
        """Return the branch, or `KeyError` for an unknown id."""
        return self.state.branches[branch_id]

    def entered(self, step_id: str) -> tuple[Via, str | None]:
        """Return how this session reached the step, and from which step.

        Read off the branch, as a fork copies `received.via` without the step behind it.
        """
        state = self.state
        branch = state.branches[state.steps[step_id].branch_id]
        position = branch.step_ids.index(step_id)
        if position:
            return Via.NEXT, branch.step_ids[position - 1]
        if branch.spawning_step_id is None:
            return Via.START, None
        return Via.SPAWN, branch.spawning_step_id

    def _change[T](self, change: Callable[[SessionState], tuple[SessionState, T]]) -> T:
        return self._store.update(self._id, change)

    def _node(self, state: SessionState, step_id: str) -> Node:
        return self._graph.node(state.steps[step_id].node_id)

    def view(self, step_id: str) -> StepView:
        """Return a read-only copy of what the step sees, or `KeyError` if unknown."""
        return _view(self.state, step_id)

    def facts(self, step_id: str) -> dict[str, JsonValue]:
        """Return the current value of each fact the step's node declares."""
        declared = self._node(self.state, step_id).facts
        facts = Facts(declared, self._facts, self._id)
        return {name: facts[name] for name in declared}

    def _require_active(self, state: SessionState, step_id: str) -> Step:
        step = state.steps[step_id]
        if step.status is StepStatus.CLOSED:
            raise Refused(Refusal.STEP_CLOSED, f"step {step_id} is closed")
        if step.status is StepStatus.WAITING:
            raise Refused(Refusal.STEP_WAITING, f"step {step_id} is waiting")
        return step

    def _require_unblocked(self, state: SessionState, step_id: str) -> None:
        if _open_blocking_children(state, step_id):
            msg = f"step {step_id} has an open blocking branch"
            raise Refused(Refusal.BLOCKED_BY_SIDE_BRANCH, msg)

    def _holds(self, state: SessionState, step_id: str, edge: Next | Spawn) -> bool:
        if edge.when is None:
            return True
        facts = Facts(self._node(state, step_id).facts, self._facts, self._id)
        return edge.when(_view(state, step_id), facts)

    def _usable(self, state: SessionState, step_id: str, edge: Next | Spawn) -> None:
        if not self._holds(state, step_id, edge):
            msg = f"the condition of the edge to {edge.target} is false"
            raise Refused(Refusal.CONDITION_FALSE, msg)

    def _edge[E: (Next, Spawn)](
        self, state: SessionState, step_id: str, edges: tuple[E, ...], target: str
    ) -> E:
        for edge in edges:
            if edge.target == target:
                self._usable(state, step_id, edge)
                return edge
        node_id = state.steps[step_id].node_id
        raise Refused(Refusal.NOT_AN_EDGE, f"{node_id} has no such edge: {target}")

    def available(self, step_id: str) -> Available:
        """Return the edges the step may take now and whether it may report."""
        state = self.state
        step = state.steps[step_id]
        node = self._node(state, step_id)
        if step.status is not StepStatus.ACTIVE:
            return Available(next=(), spawn=(), can_report=False)
        blocked = bool(_open_blocking_children(state, step_id))
        return Available(
            next=()
            if blocked
            else tuple(e.target for e in node.next if self._holds(state, step_id, e)),
            spawn=tuple(e.target for e in node.spawn if self._holds(state, step_id, e)),
            can_report=(
                node.report is not None and step.branch_id != MAIN and not blocked
            ),
        )

    def take_next(
        self,
        step_id: str,
        target: str,
        fields: Mapping[str, object] | None = None,
        note: str | None = None,
    ) -> str:
        """Close the step and open a new one on the same branch. Return its id."""

        def change(state: SessionState) -> tuple[SessionState, str]:
            step = self._require_active(state, step_id)
            self._require_unblocked(state, step_id)
            node = self._node(state, step_id)
            self._edge(state, step_id, node.next, target)
            accepts = self._graph.node(target).accepts
            handover = _check_fields(accepts, fields, target)
            passed = self._passed_handles(state, step_id, accepts, handover)
            for branch in _held_open(state, step_id):
                if branch.id not in passed:
                    state, _ = close_branch(
                        state, branch.id, Outcome.CANCELLED, {}, None
                    )
            state = _close_step(state, step_id)
            received = Received(via=Via.NEXT, fields=handover, note=note)
            state, new_id = _open_step(state, step.branch_id, target, received)
            for branch_id in passed:
                moved = state.branches[branch_id].model_copy(
                    update={"holder_id": new_id}
                )
                state = _with_branch(state, moved)
            return state, new_id

        return self._change(change)

    def _passed_handles(
        self,
        state: SessionState,
        step_id: str,
        accepts: type[Fields] | None,
        handover: dict[str, JsonValue],
    ) -> list[str]:
        """Return the branch ids the handover passes, refusing any that is not held."""
        passed: list[str] = []
        for name, (shape, many) in handle_fields(accepts).items():
            value = handover.get(name)
            if value is None:
                continue
            values = value if many else [value]
            assert isinstance(values, list)  # noqa: S101 - the fields validated
            for one in values:
                assert isinstance(one, str)  # noqa: S101 - the fields validated as str
                branch = state.branches.get(one)
                if branch is None:
                    reason = "is unknown"
                elif branch.blocking:
                    reason = "is a blocking call, which has no handle"
                elif branch.holder_id != step_id:
                    reason = f"is not held by step {step_id}"
                elif self._spawn_edge(state, branch).report is not shape:
                    reason = f"does not report {shape.__name__}"
                elif one in passed:
                    reason = "is passed twice"
                else:
                    passed.append(one)
                    continue
                msg = f"handle {one!r} in {name!r} {reason}"
                raise Refused(Refusal.HANDLE_MISMATCH, msg)
        return passed

    def _spawn_edge(self, state: SessionState, branch: Branch) -> Spawn:
        """Return the spawn edge that opened the branch."""
        assert branch.spawning_step_id is not None  # noqa: S101 - only main has none
        spawner = state.steps[branch.spawning_step_id].node_id
        first = state.steps[branch.step_ids[0]].node_id
        return next(e for e in self._graph.node(spawner).spawn if e.target == first)

    def spawn(
        self,
        step_id: str,
        target: str,
        fields: Mapping[str, object] | None = None,
        note: str | None = None,
    ) -> str:
        """Open a branch from the step, which stays open. Return the branch id."""

        def change(state: SessionState) -> tuple[SessionState, str]:
            self._require_active(state, step_id)
            node = self._node(state, step_id)
            edge = self._edge(state, step_id, node.spawn, target)
            accepts = self._graph.node(target).accepts
            brief = _check_fields(accepts, fields, target)
            _refuse_handles(accepts, brief, "a spawn")
            branch_id, state = state.issue_branch_id()
            branch = Branch(
                id=branch_id,
                parent_id=state.steps[step_id].branch_id,
                spawning_step_id=step_id,
                holder_id=step_id,
                blocking=edge.blocking,
                step_ids=(),
                report=None,
            )
            state = _with_branch(state, branch)
            received = Received(via=Via.SPAWN, fields=brief, note=note)
            state, _ = _open_step(state, branch_id, target, received)
            return state, branch_id

        return self._change(change)

    def write(self, step_id: str, key: str, value: JsonValue) -> None:
        """Record a value under a key the node declares in `writes`, on the step."""

        def change(state: SessionState) -> tuple[SessionState, None]:
            step = state.steps[step_id]
            if step.status is StepStatus.CLOSED:
                raise Refused(Refusal.STEP_CLOSED, f"step {step_id} is closed")
            if key not in self._node(state, step_id).writes:
                msg = f"{step.node_id} does not declare {key!r} in `writes`"
                raise Refused(Refusal.WRITE_UNDECLARED, msg)
            _require_finite(value, f"value {key!r}")
            values = {**step.values, key: value}
            return _with_step(state, step.model_copy(update={"values": values})), None

        self._change(change)

    def append(self, step_id: str, entry: JsonValue) -> None:
        """Append an entry to the step's thread."""

        def change(state: SessionState) -> tuple[SessionState, None]:
            step = state.steps[step_id]
            if step.status is StepStatus.CLOSED:
                raise Refused(Refusal.STEP_CLOSED, f"step {step_id} is closed")
            _require_finite(entry, "the thread entry")
            self._threads.append(self._id, step_id, entry)
            return state, None

        self._change(change)

    def report(
        self,
        step_id: str,
        fields: Mapping[str, object] | None = None,
        note: str | None = None,
    ) -> str:
        """End the step's branch with a report. Return the step it landed on."""

        def change(state: SessionState) -> tuple[SessionState, str]:
            step = self._require_active(state, step_id)
            if step.branch_id == MAIN:
                raise Refused(Refusal.MAIN_CANNOT_REPORT, "main never ends")
            model = self._node(state, step_id).report
            if model is None:
                msg = f"{step.node_id} may not report"
                raise Refused(Refusal.NOT_REPORTABLE, msg)
            self._require_unblocked(state, step_id)
            checked = _check_fields(model, fields, f"{step.node_id} report")
            return close_branch(state, step.branch_id, Outcome.DONE, checked, note)

        return self._change(change)

    def _open_branch(self, state: SessionState, branch_id: str) -> Branch:
        branch = state.branches[branch_id]
        if branch.parent_id is None:
            raise Refused(Refusal.MAIN_CANNOT_END, "main never ends")
        if branch.report is not None:
            raise Refused(Refusal.BRANCH_CLOSED, f"branch {branch_id} has ended")
        return branch

    def cancel(self, branch_id: str, by: str | None = None) -> str:
        """Cancel an open branch and its open descendants. Return the step reported to.

        `by` is the holding step's id, or None for the user.
        """

        def change(state: SessionState) -> tuple[SessionState, str]:
            branch = self._open_branch(state, branch_id)
            if by is not None and state.steps[by].status is StepStatus.CLOSED:
                raise Refused(Refusal.STEP_CLOSED, f"step {by} is closed")
            if by is not None and by != branch.holder_id:
                msg = f"step {by} does not hold branch {branch_id}"
                raise Refused(Refusal.NOT_HOLDER, msg)
            return close_branch(state, branch_id, Outcome.CANCELLED, {}, None)

        return self._change(change)

    def fail(self, branch_id: str, note: str) -> str:
        """Declare an open branch dead. Return the step its failed report landed on."""

        def change(state: SessionState) -> tuple[SessionState, str]:
            self._open_branch(state, branch_id)
            return close_branch(state, branch_id, Outcome.FAILED, {}, note)

        return self._change(change)

    def wait(self, step_id: str, on: WaitFor) -> None:
        """Make an active step wait. Waiting on a branch needs an open child branch."""

        def change(state: SessionState) -> tuple[SessionState, None]:
            step = self._require_active(state, step_id)
            if on is WaitFor.BRANCH and not any(
                b.holder_id == step_id and b.report is None
                for b in state.branches.values()
            ):
                msg = f"step {step_id} has no open branch to wait for"
                raise Refused(Refusal.NOTHING_TO_WAIT_FOR, msg)
            waiting = step.model_copy(update={"status": StepStatus.WAITING, "wait": on})
            return _with_step(state, waiting), None

        self._change(change)

    def resume(self, step_id: str) -> None:
        """Make a waiting step active again."""

        def change(state: SessionState) -> tuple[SessionState, None]:
            step = state.steps[step_id]
            if step.status is not StepStatus.WAITING:
                raise Refused(Refusal.NOT_WAITING, f"step {step_id} is not waiting")
            woken = step.model_copy(update={"status": StepStatus.ACTIVE, "wait": None})
            return _with_step(state, woken), None

        self._change(change)

    def deliver(self, step_id: str, event: JsonValue) -> None:
        """Append an event to a step waiting on an event, and make it active.

        Delivery is per step, not per wait: any event wakes a step parked on an
        event, so callers correlate events with the wait they mean to complete.
        """

        def change(state: SessionState) -> tuple[SessionState, None]:
            step = state.steps[step_id]
            if step.status is not StepStatus.WAITING or step.wait is not WaitFor.EVENT:
                msg = f"step {step_id} is not waiting for an event"
                raise Refused(Refusal.NOT_WAITING_FOR_EVENT, msg)
            _require_finite(event, "the event")
            update = {
                "status": StepStatus.ACTIVE,
                "wait": None,
                "events": (*step.events, event),
            }
            return _with_step(state, step.model_copy(update=update)), None

        self._change(change)

    def holder(self) -> str:
        """Return the id of the deepest interactive step on the blocking chain.

        The chain is followed from main.
        """
        state = self.state
        step = _current_step(state, state.branches[MAIN])
        held = step.id
        # Latest by branch number, so a store that reorders JSON keys cannot move it.
        while children := _open_blocking_children(state, step.id):
            step = _current_step(state, children[-1])
            if self._graph.kind(step.node_id) is NodeKind.INTERACTIVE:
                held = step.id
        return held


class Engine:
    """Starts sessions and reopens stored ones, over one graph and one store."""

    def __init__(
        self,
        graph: Graph,
        store: SessionStore,
        facts: FactProvider | None = None,
        threads: ThreadStore | None = None,
    ) -> None:
        self._graph = graph
        self._store = store
        self._facts = facts
        self._threads = threads if threads is not None else InMemoryThreads()

    def start(
        self,
        entry: str,
        fields: Mapping[str, object] | None = None,
        note: str | None = None,
        *,
        session_id: str | None = None,
    ) -> Session:
        """Start a session at an entry node, under `session_id` or a fresh uuid."""
        if entry not in self._graph.ids or not self._graph.node(entry).entry:
            raise Refused(Refusal.NOT_ENTRY, f"{entry} is not an entry node")
        accepts = self._graph.node(entry).accepts
        handover = _check_fields(accepts, fields, entry)
        _refuse_handles(accepts, handover, "start")
        received = Received(via=Via.START, fields=handover, note=note)
        state, _ = _first_step(session_id, entry, received)
        return self._create(state)

    def fork(
        self, source_id: str, step_id: str, *, session_id: str | None = None
    ) -> Session:
        """Start a session on a copy of one step of `source_id`, or `KeyError`.

        The new step runs the same node, with what the source step received and
        the values it recorded. The node need not be an entry.
        """
        source = self._store.load(source_id).steps[step_id]
        state, new_id = _first_step(
            session_id, source.node_id, copy.deepcopy(source.received)
        )
        step = state.steps[new_id].model_copy(
            update={"values": copy.deepcopy(source.values)}
        )
        return self._create(_with_step(state, step))

    def _create(self, state: SessionState) -> Session:
        self._store.create(state)
        return Session(
            self._graph, self._store, state.session_id, self._threads, self._facts
        )

    def open(self, session_id: str) -> Session:
        """Return a handle on a stored session, or `KeyError` for an unknown id."""
        self._store.load(session_id)
        return Session(self._graph, self._store, session_id, self._threads, self._facts)
