"""A session's walk through the context graph, read from its stored spans."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, JsonValue

from console.api.conversation import parse_json
from console.store.spans import ATTR_GRAPH_HASH, TURN_SPAN_NAME

if TYPE_CHECKING:
    from console.store.graphs import GraphDefinition, GraphEdge, GraphNode
    from console.store.spans import SpanRecord

_STEP_ID = "pypsa_app.step_id"
_NODE_ID = "pypsa_app.node_id"
_VIA = "pypsa_app.step_via"
_FROM = "pypsa_app.step_from"
_BRANCH_ID = "pypsa_app.branch_id"
_STATUS = "pypsa_app.step_status"
_BLOCKING = "pypsa_app.blocking"
_OUTCOME = "pypsa_app.outcome"
_FACT_PREFIX = "pypsa_app.fact."
_RECEIVED = "pypsa_app.received"
_RECEIVED_NOTE = "pypsa_app.received_note"
_REPORT = "pypsa_app.report"
_REPORT_NOTE = "pypsa_app.report_note"
_VALUES = "pypsa_app.values"
_MAIN = "main"

Via = Literal["start", "next", "spawn"]
Status = Literal["active", "waiting", "closed"]
Outcome = Literal["done", "failed", "cancelled"]


class WalkBranch(BaseModel):
    """Main or one side branch, `blocking` being None on main."""

    id: str
    node_id: str
    blocking: bool | None
    spawned_from: str | None
    open: bool
    outcome: Outcome | None
    report_to: str | None


class TraceRef(BaseModel):
    """The span a step's trace starts at."""

    message_id: str
    span_id: str


class StepPayload(BaseModel):
    """What a step was handed and gave back, sent at level `content` only."""

    received: dict[str, JsonValue]
    received_note: str | None
    report: dict[str, JsonValue] | None
    report_note: str | None
    values: dict[str, JsonValue]


class StepEdge(BaseModel):
    """One of the node's edges as this step found it, `steps` having taken it."""

    target: str
    type: Literal["next", "spawn"]
    condition: str | None
    blocking: bool | None
    state: Literal["taken", "open", "closed", "unknown"]
    steps: list[str]
    fact: str | None
    value: JsonValue


class WalkStep(BaseModel):
    """One entry of a node, with what the spans said about it last."""

    id: str
    seq: int
    node_id: str
    branch_id: str
    via: Via
    entered_from: str | None
    entered_from_node: str | None
    status: Status
    opened_at: datetime
    closed_at: datetime | None
    turns: list[str]
    trace: TraceRef | None
    facts: dict[str, JsonValue]
    outcome: Outcome | None
    payload: StepPayload | None
    edges: list[StepEdge] | None


class SessionWalk(BaseModel):
    """The branches and steps a session walked."""

    session_id: str
    missing: Literal["no_spans", "no_graph_attributes"] | None
    definition_hash: str | None
    definition_held: bool
    current_step_id: str | None
    branches: list[WalkBranch]
    steps: list[WalkStep]


def _time(ns: int) -> datetime:
    return datetime.fromtimestamp(ns / 1_000_000_000, tz=UTC)


def _number(step_id: str) -> int:
    return int("".join(c for c in step_id if c.isdigit()) or 0)


class _Step:
    """The spans of one step."""

    def __init__(self, step_id: str, spans: list[SpanRecord]) -> None:
        self.id = step_id
        self.spans = sorted(spans, key=lambda s: (s.start_ns, s.span_id))
        # A span holds the step as of its end, so the latest end wins each attribute.
        self.attributes: dict[str, Any] = {}
        for span in sorted(spans, key=lambda s: (s.end_ns, s.start_ns)):
            self.attributes.update(span.attributes)
        self.start_ns = self.spans[0].start_ns
        self.end_ns = max(s.end_ns for s in spans)
        self.opened_ns = self.start_ns
        self.closed_ns: int | None = None

    @property
    def status(self) -> Status:
        return "closed" if self.closed_ns is not None else self.attributes[_STATUS]


def _steps(spans: list[SpanRecord]) -> list[_Step]:
    """Return the session's steps in the order they opened."""
    grouped: dict[str, list[SpanRecord]] = {}
    for span in spans:
        if step_id := span.attributes.get(_STEP_ID):
            grouped.setdefault(step_id, []).append(span)
    steps = {step_id: _Step(step_id, group) for step_id, group in grouped.items()}
    for step in steps.values():
        if step.attributes[_STATUS] == "closed":
            step.closed_ns = step.end_ns
        previous = steps.get(step.attributes.get(_FROM))
        if step.attributes[_VIA] == "next" and previous is not None:
            step.opened_ns = previous.end_ns
    for step in steps.values():
        previous = steps.get(step.attributes.get(_FROM))
        if step.attributes[_VIA] == "next" and previous is not None:
            # Left by `next`, whether or not its last status arrived.
            previous.closed_ns = previous.closed_ns or step.opened_ns
    return sorted(
        steps.values(), key=lambda s: (s.opened_ns, s.start_ns, _number(s.id))
    )


def definition_hash(spans: list[SpanRecord]) -> str | None:
    """Return the graph version the walk is read against, the latest turn's first."""
    walked = [
        s for s in spans if _STEP_ID in s.attributes and ATTR_GRAPH_HASH in s.attributes
    ]
    if not walked:
        return None
    latest = max(walked, key=lambda s: (s.name == TURN_SPAN_NAME, s.end_ns))
    return latest.attributes[ATTR_GRAPH_HASH]


def _decoded(value: Any) -> Any:
    """`value`, read back from JSON if the app sent a list or object as text."""
    parsed = parse_json(value)
    return parsed if isinstance(parsed, list | dict) else value


def _facts(step: _Step) -> dict[str, Any]:
    return {
        key.removeprefix(_FACT_PREFIX): _decoded(value)
        for key, value in step.attributes.items()
        if key.startswith(_FACT_PREFIX)
    }


def _payload(step: _Step) -> StepPayload | None:
    attributes = step.attributes
    if _RECEIVED not in attributes:
        return None
    report = attributes.get(_REPORT)
    return StepPayload(
        received=parse_json(attributes[_RECEIVED]),
        received_note=attributes.get(_RECEIVED_NOTE),
        report=None if report is None else parse_json(report),
        report_note=attributes.get(_REPORT_NOTE),
        values=parse_json(attributes.get(_VALUES, {})),
    )


def _trace(step: _Step) -> TraceRef | None:
    return next(
        (
            TraceRef(message_id=s.message_id, span_id=s.span_id)
            for s in step.spans
            if s.message_id
        ),
        None,
    )


def _edge(
    edge: GraphEdge, node: GraphNode, facts: dict[str, Any], entered: list[_Step]
) -> StepEdge:
    taken = [
        s.id
        for s in entered
        if s.attributes[_NODE_ID] == edge.target and s.attributes[_VIA] == edge.type
    ]
    fact, value = None, None
    if taken:
        state = "taken"
    elif edge.condition is None:
        state = "open"
    elif edge.condition in node.facts and (
        # The app leaves a null fact out, and reads every one on these nodes.
        node.kind == "interactive" or edge.condition in facts
    ):
        fact, value = edge.condition, facts.get(edge.condition)
        state = "open" if value else "closed"
    else:
        state = "unknown"
    return StepEdge(
        target=edge.target,
        type=edge.type,
        condition=edge.condition,
        blocking=edge.blocking,
        state=state,
        steps=taken,
        fact=fact,
        value=value,
    )


def _edges(
    step: _Step, steps: list[_Step], definition: GraphDefinition | None
) -> list[StepEdge] | None:
    node_id = step.attributes[_NODE_ID]
    nodes = definition.nodes if definition else []
    node = next((n for n in nodes if n.id == node_id), None)
    if definition is None or node is None:
        return None
    entered = [s for s in steps if s.attributes.get(_FROM) == step.id]
    facts = _facts(step)
    return [
        _edge(e, node, facts, entered) for e in definition.edges if e.source == node_id
    ]


def _reported_ns(steps: list[_Step]) -> int:
    """When the branch of `steps` ended: the first span that told its outcome."""
    ends = [s.end_ns for step in steps for s in step.spans if _OUTCOME in s.attributes]
    return min(ends) if ends else steps[-1].end_ns


def _branch(branch_id: str, own: list[_Step], steps: list[_Step]) -> WalkBranch:
    first = own[0]
    outcome = next(
        (s.attributes[_OUTCOME] for s in reversed(own) if _OUTCOME in s.attributes),
        None,
    )
    spawned_from = (
        first.attributes.get(_FROM) if first.attributes[_VIA] == "spawn" else None
    )
    blocking = first.attributes.get(_BLOCKING)
    is_open = outcome is None and own[-1].status != "closed"
    report_to = None
    if spawned_from is not None and not is_open:
        report_to = spawned_from
        if not blocking:
            report_to = _holder_at(spawned_from, _reported_ns(own), steps)
    return WalkBranch(
        id=branch_id,
        node_id=first.attributes[_NODE_ID],
        blocking=blocking,
        spawned_from=spawned_from,
        open=is_open,
        outcome=outcome,
        report_to=report_to,
    )


def _holder_at(spawner_id: str, ns: int, steps: list[_Step]) -> str | None:
    """Return the latest step on the spawner's branch that was open by `ns`."""
    spawner = next((s for s in steps if s.id == spawner_id), None)
    if spawner is None:
        return None
    branch_id = spawner.attributes[_BRANCH_ID]
    held = [
        s for s in steps if s.attributes[_BRANCH_ID] == branch_id and s.opened_ns <= ns
    ]
    return held[-1].id if held else None


def build_walk(
    session_id: str,
    spans: list[SpanRecord],
    definition: GraphDefinition | None,
) -> SessionWalk:
    """Return the walk `spans` tell, `missing` saying why there is none."""
    steps = _steps(spans)
    nodes = {step.id: step.attributes[_NODE_ID] for step in steps}
    by_branch: dict[str, list[_Step]] = {}
    for step in steps:
        by_branch.setdefault(step.attributes[_BRANCH_ID], []).append(step)
    # Stable, so the side branches keep the order of their first step.
    branch_ids = sorted(by_branch, key=lambda b: b != _MAIN)
    main = by_branch.get(_MAIN)
    missing = None
    if not steps:
        missing = "no_graph_attributes" if spans else "no_spans"
    return SessionWalk(
        session_id=session_id,
        missing=missing,
        definition_hash=definition_hash(spans),
        definition_held=definition is not None,
        current_step_id=main[-1].id if main and main[-1].status != "closed" else None,
        branches=[_branch(b, by_branch[b], steps) for b in branch_ids],
        steps=[
            WalkStep(
                id=step.id,
                seq=seq,
                node_id=nodes[step.id],
                branch_id=step.attributes[_BRANCH_ID],
                via=step.attributes[_VIA],
                entered_from=step.attributes.get(_FROM),
                entered_from_node=nodes.get(step.attributes.get(_FROM)),
                status=step.status,
                opened_at=_time(step.opened_ns),
                closed_at=None if step.closed_ns is None else _time(step.closed_ns),
                turns=list(
                    dict.fromkeys(s.message_id for s in step.spans if s.message_id)
                ),
                trace=_trace(step),
                facts=_facts(step),
                outcome=step.attributes.get(_OUTCOME),
                payload=_payload(step),
                edges=_edges(step, steps, definition),
            )
            for seq, step in enumerate(steps, 1)
        ],
    )
