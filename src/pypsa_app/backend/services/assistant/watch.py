"""A monitor's `watch` branch: spawned on arming, reported through on a wake.

The graph carries only the report-back role. Whether and when a monitor wakes stays
with `monitors.py`, and the stamp that wins a wake stays with `resume.py`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from contextgraph import WaitFor
from pypsa_app.backend.services.assistant.graph import MAIN, chat_engine, chat_graph
from pypsa_app.backend.services.assistant.walk import record_branch

if TYPE_CHECKING:
    import uuid
    from collections.abc import Iterable

    from sqlalchemy.orm import Session

    from contextgraph import Session as GraphSession
    from pypsa_app.backend.models import AgentMonitor


def _spawn(
    db: Session,
    session: GraphSession,
    monitor: AgentMonitor,
    step_id: str | None = None,
) -> str:
    step_id = step_id or session.branch(MAIN).step_ids[-1]
    branch_id = session.spawn(step_id, "watch", {"monitor_id": str(monitor.id)})
    session.wait(session.branch(branch_id).step_ids[0], WaitFor.EVENT)
    monitor.branch_id = branch_id
    record_branch(db, session, chat_graph(), branch_id)
    return branch_id


def spawn_watch(db: Session, session_id: uuid.UUID, monitor: AgentMonitor) -> str:
    """Open the monitor's `watch` branch and store its id on the row.

    The monitor row must be flushed, and the caller commits the write transaction.
    """
    return _spawn(db, chat_engine(db).open(str(session_id)), monitor)


def _is_open(session: GraphSession, branch_id: str | None) -> bool:
    branches = session.state.branches
    return (
        branch_id is not None
        and branch_id in branches
        and branches[branch_id].report is None
    )


def report_wake(
    db: Session,
    session_id: uuid.UUID,
    monitor: AgentMonitor,
    wake: Literal["fired", "expired", "early"],
    note: str,
) -> str:
    """Report a stamped wake through the monitor's branch, return the landing step.

    A monitor without an open branch gets a fresh one first, and an early wake
    spawns another from the landing step. Runs in the caller's write transaction,
    never commits.
    """
    # Deferred: the job runner's import chain leads back into the monitors module.
    from pypsa_app.backend.services.assistant.job_runner import (  # noqa: PLC0415
        JobRunner,
    )

    session = chat_engine(db).open(str(session_id))
    if not _is_open(session, monitor.branch_id):
        _spawn(db, session, monitor)
    branch_id = str(monitor.branch_id)
    job_step = session.branch(branch_id).step_ids[0]
    session.deliver(
        job_step, {"monitor_id": str(monitor.id), "wake": wake, "note": note}
    )
    JobRunner(chat_graph()).run(session, job_step)
    ended = session.branch(branch_id)
    landed = str(ended.holder_id)
    if ended.report is not None:
        record_branch(db, session, chat_graph(), branch_id)
    if wake == "early":
        _spawn(db, session, monitor, landed)
    return landed


def cancel_watches(
    db: Session, session_id: uuid.UUID, branch_ids: Iterable[str | None]
) -> None:
    """Cancel each of `branch_ids` still open, in the caller's write transaction."""
    session = chat_engine(db).open(str(session_id))
    for branch_id in branch_ids:
        if branch_id is not None and _is_open(session, branch_id):
            session.cancel(branch_id, by=None)
            record_branch(db, session, chat_graph(), branch_id)
