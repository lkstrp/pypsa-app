"""The job runner: executes a job node's `run` against its step.

A job that returns without reporting or failing is parked again on an event.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, cast

from contextgraph import WaitFor
from pypsa_app.backend.services.assistant.side_branch import FAILURE_CAP

if TYPE_CHECKING:
    from contextgraph import Graph, Job, Received, Session
    from contextgraph.state import JsonValue

logger = logging.getLogger(__name__)


class JobCall:
    """What a job's `run` is handed: the step's inputs and its way to report."""

    def __init__(self, session: Session, step_id: str) -> None:
        self._session, self._step_id = session, step_id
        step = session.step(step_id)
        self.received: Received = step.received
        self.events: tuple[JsonValue, ...] = step.events
        self.settled = False

    def report(self, fields: dict, note: str | None = None) -> None:
        """Report `fields`, which closes the job's branch."""
        self._session.report(self._step_id, fields, note)
        self.settled = True

    def fail(self, note: str) -> None:
        """Fail the job's branch with `note`."""
        branch_id = self._session.step(self._step_id).branch_id
        self._session.fail(branch_id, note[:FAILURE_CAP])
        self.settled = True


class JobRunner:
    """Runs the job nodes of one graph."""

    def __init__(self, graph: Graph) -> None:
        self._graph = graph

    def run(self, session: Session, step_id: str) -> None:
        """Run the job of `step_id` once, over the session's current state.

        A run that raises fails the branch. One that neither reports nor fails
        parks the step on an event.
        """
        node = cast("Job", self._graph.node(session.step(step_id).node_id))
        call = JobCall(session, step_id)
        try:
            node.run(call)
        except Exception:
            logger.warning("A job failed", extra={"step_id": step_id}, exc_info=True)
            if not call.settled:
                call.fail("the job failed: internal error")
            return
        if not call.settled:
            session.wait(step_id, WaitFor.EVENT)
