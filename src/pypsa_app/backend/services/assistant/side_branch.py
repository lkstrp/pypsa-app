"""The database side of a side branch, driven from `agent/spawn.py`."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from contextgraph import Engine, Refusal, Refused
from pypsa_app.backend.database import begin_write
from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.models import AgentMessage, AgentRun, MessageStatus, utcnow
from pypsa_app.backend.observability import telemetry
from pypsa_app.backend.services.assistant.graph_store import (
    DbSessionStore,
    MessageThreads,
)
from pypsa_app.backend.services.assistant.turn_input import node_model_config
from pypsa_app.backend.services.assistant.turn_scope import load_turn_session
from pypsa_app.backend.services.assistant.walk import record_branch, try_step_walk

if TYPE_CHECKING:
    import uuid
    from collections.abc import Callable, Mapping
    from datetime import datetime

    from sqlalchemy.orm import Session

    from contextgraph import Fields, Graph
    from pypsa_app.backend.observability.telemetry import StepWalk
    from pypsa_app.backend.services.assistant.turn_types import ModelConfig

FAILURE_CAP = 500


@dataclass(frozen=True)
class Opened:
    """A side branch the engine opened, and the model its first step runs on."""

    branch_id: str
    step_id: str
    config: ModelConfig
    walk: StepWalk | None


@dataclass(frozen=True)
class Closed:
    """How the closing ended the branch, `failure` is None when it reported."""

    failure: str | None
    walk: StepWalk | None


def write_transaction[T](db: Session, fn: Callable[[Session], T]) -> T:
    """Run `fn` on `db` in one committed transaction holding the write lock."""
    db.rollback()  # the caller's access check began a read, begin_write needs none
    begin_write(db)
    try:
        result = fn(db)
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return result


def _session(graph: Graph, db: Session, session_id: uuid.UUID) -> Any:
    engine = Engine(graph, DbSessionStore(db), threads=MessageThreads(db))
    return engine.open(str(session_id))


def _walk(db: Session, graph: Graph, session: Any, branch_id: str) -> StepWalk | None:
    """Read the walk of the branch's last step, None with tracing off."""
    if not telemetry.enabled():
        return None
    step_id = session.branch(branch_id).step_ids[-1]
    return try_step_walk(db, session, graph, step_id, gates=False)


def open_branch(
    db: Session,
    graph: Graph,
    session_id: uuid.UUID,
    step_id: str,
    target: str,
    fields: Mapping[str, Any],
    note: str | None,
) -> Opened | str:
    """Spawn `target` from `step_id` and resolve its model.

    Return the refusal reason when the engine refuses or no model is available, the
    branch it opened having been failed.
    """
    session = _session(graph, db, session_id)
    try:
        branch_id = session.spawn(step_id, target, fields, note)
    except Refused as e:
        return str(e)
    try:
        config = node_model_config(
            db, target, load_turn_session(db, session_id).model_overrides, graph
        )
    except UnavailableError as e:
        session.fail(branch_id, str(e)[:FAILURE_CAP])
        record_branch(db, session, graph, branch_id)
        return e.detail
    return Opened(
        branch_id,
        session.branch(branch_id).step_ids[0],
        config,
        _walk(db, graph, session, branch_id),
    )


def close_branch(  # noqa: PLR0913 one closing, named by its parts
    db: Session,
    graph: Graph,
    *,
    session_id: uuid.UUID,
    message_id: uuid.UUID,
    opened: Opened,
    agent: str,
    call_id: str,
    brief: dict[str, Any],
    report: Fields | None,
    report_note: str | None,
    failure: str | None,
    transcript: list[Any],
    usage: Mapping[str, int],
    started_at: datetime,
) -> Closed:
    """File the side row and the run, then report the branch or fail it."""
    session = _session(graph, db, session_id)
    filed = report if failure is None else None
    row = AgentMessage(
        session_id=session_id,
        role="assistant",
        step_id=opened.step_id,
        parts={},
        status=MessageStatus.ERROR if failure else MessageStatus.COMPLETE,
        model_messages=transcript,
        completed_at=utcnow(),
    )
    db.add(row)
    db.flush()
    session.append(opened.step_id, {"message_id": str(row.id)})
    if filed is not None:
        try:
            session.report(opened.step_id, filed.model_dump(), report_note)
        except Refused as e:
            failure = str(e)[:FAILURE_CAP]
            filed = None
    if filed is None:
        failure = failure or "the node ended without a report"
        session.fail(opened.branch_id, failure)
    # Read before the run row, so a refused row fails the commit, not this read.
    walk = _walk(db, graph, session, opened.branch_id)
    db.add(
        AgentRun(
            session_id=session_id,
            message_id=message_id,
            call_id=opened.branch_id,
            agent=agent,
            parent_call_id=call_id,
            input=brief,
            output=filed.model_dump(mode="json") if filed is not None else None,
            status="succeeded" if filed is not None else "failed",
            error=failure,
            requests=usage["requests"],
            input_tokens=usage["input_tokens"],
            output_tokens=usage["output_tokens"],
            cache_read_tokens=usage["cache_read_tokens"],
            cache_write_tokens=usage["cache_write_tokens"],
            started_at=started_at,
            finished_at=utcnow(),
        )
    )
    return Closed(failure, walk)


def fail_branch(
    db: Session, graph: Graph, session_id: uuid.UUID, branch_id: str, reason: str
) -> StepWalk | None:
    """Close the branch with a failed report."""
    session = _session(graph, db, session_id)
    session.fail(branch_id, reason[:FAILURE_CAP])
    return _walk(db, graph, session, branch_id)


def cancel_branch(
    db: Session, graph: Graph, session_id: uuid.UUID, branch_id: str
) -> StepWalk | None:
    """Close the branch with a cancelled report, unless its close already committed."""
    session = _session(graph, db, session_id)
    try:
        session.cancel(branch_id, by=None)
    except Refused as e:
        # Only the locked call knows whether a concurrent close just committed.
        if e.refusal is not Refusal.BRANCH_CLOSED:
            raise
    return _walk(db, graph, session, branch_id)
