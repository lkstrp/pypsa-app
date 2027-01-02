"""A step of the session's walk through its graph, read for the spans."""

from __future__ import annotations

import logging
from functools import partial
from typing import TYPE_CHECKING

from pypsa_app.backend.database import after_commit, savepoint
from pypsa_app.backend.observability import telemetry
from pypsa_app.backend.observability.telemetry import StepWalk
from pypsa_app.backend.services.assistant.graph import chat_engine
from pypsa_app.backend.services.assistant.graph_definition import graph_hash

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    import contextgraph
    from contextgraph import Graph
    from pypsa_app.backend.services.access.policy import Access

logger = logging.getLogger(__name__)


def step_walk(
    session: contextgraph.Session,
    graph: Graph,
    step_id: str,
    *,
    gates: bool = False,
) -> StepWalk:
    """Return where `step_id` stands in the walk, with its facts if `gates`."""
    state = session.state
    step = state.steps[step_id]
    branch = state.branches[step.branch_id]
    via, entered_from = session.entered(step_id)
    # Main is not a call, so it neither blocks nor reports.
    called = branch.spawning_step_id is not None
    report = branch.report if called else None
    return StepWalk(
        session_id=state.session_id,
        node_id=step.node_id,
        step_id=step.id,
        branch_id=branch.id,
        via=via.value,
        entered_from=entered_from,
        status=step.status.value,
        graph_hash=graph_hash(graph),
        facts=session.facts(step_id) if gates else {},
        blocking=branch.blocking if called else None,
        outcome=report.outcome.value if report else None,
        received=dict(step.received.fields),
        received_note=step.received.note,
        report=dict(report.fields) if report else None,
        report_note=report.note if report else None,
        values=dict(step.values),
    )


def try_step_walk(
    db: Session,
    session: contextgraph.Session,
    graph: Graph,
    step_id: str,
    *,
    gates: bool = True,
) -> StepWalk | None:
    """`step_walk` inside the caller's transaction, None if it fails.

    The savepoint keeps a failed read from taking the caller's writes with it.
    """
    try:
        with savepoint(db):
            return step_walk(session, graph, step_id, gates=gates)
    except Exception:
        logger.warning(
            "The step's walk could not be read",
            extra={"step_id": step_id},
            exc_info=True,
        )
        return None


def record_branch(
    db: Session, session: contextgraph.Session, graph: Graph, branch_id: str
) -> None:
    """Export the branch's last step as it stands now, once the change commits.

    For a branch no turn's span covers.
    """
    if not telemetry.enabled():
        return
    step_id = session.branch(branch_id).step_ids[-1]
    walk = try_step_walk(db, session, graph, step_id, gates=False)
    if walk is not None:
        after_commit(db, partial(telemetry.emit_node, walk))


def read_walk(
    db: Session,
    access: Access,  # noqa: ARG001 no service acts without one
    session_id: uuid.UUID,
    step_id: str,
    graph: Graph,
) -> StepWalk:
    """Return the walk of `step_id` as it stands now, with its facts."""
    session = chat_engine(db, graph).open(str(session_id))
    return step_walk(session, graph, step_id, gates=True)
