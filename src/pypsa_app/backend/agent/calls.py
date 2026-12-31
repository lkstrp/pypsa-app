"""How an agent tool reaches the app: a service call over the turn's own `Access`.

Each call opens its own session and re-resolves the turn user's `Access`, so a
user disabled or removed mid-turn is refused on the next call. Refusals and
failures come back as an `{"error": ...}` result instead of raising, since a
tool's default `retries=1` would otherwise fail the whole turn. A tool argument
the parameter schema refuses, or a chart definition a chart tool refuses itself,
comes back as pydantic-ai's retry prompt instead, so the charts toolset raises
its retry cap.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from http import HTTPStatus
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ValidationError

from pypsa_app.backend.agent.tree import TREE
from pypsa_app.backend.errors import DomainError, ErrorCode, recordstats_status
from pypsa_app.backend.services.assistant.turn_changes import save_record
from pypsa_app.backend.services.assistant.turn_scope import (
    load_turn_session,
    turn_scope,
)
from pypsa_app.backend.services.projects.workflow import workflow_status
from recordstats import RecordStatsError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from sqlalchemy.orm import Session

    from pypsa_app.backend.agent.deps import TurnDeps
    from pypsa_app.backend.services.access.policy import Access
    from pypsa_app.backend.services.assistant.turn_scope import TurnSession

logger = logging.getLogger(__name__)


class CallError(Exception):
    """A service call that did not return."""

    code: ErrorCode | None = None


class CallRefusal(CallError):  # noqa: N818 named for its pair
    """A `DomainError` below 500 or an invalid argument."""

    def __init__(
        self,
        status: int,
        detail: str,
        code: ErrorCode | None = None,
        body: dict[str, Any] | None = None,
    ) -> None:
        self.status = status
        self.detail = detail
        self.code = code
        self.body = body if body is not None else {"detail": detail}
        super().__init__(detail)


class CallFailure(CallError):  # noqa: N818 named for its pair
    """A `DomainError` of 500 or above, or an unexpected exception."""


def _from_domain(error: DomainError) -> CallRefusal:
    return CallRefusal(error.status_code, error.detail, error.code, error.body())


def _classify(error: Exception, action: str) -> CallError:
    """Return the `CallError` a service's exception becomes."""
    if isinstance(error, DomainError):
        if error.status_code < HTTPStatus.INTERNAL_SERVER_ERROR:
            return _from_domain(error)
        return CallFailure(f"{action} failed: {error.detail}")
    if isinstance(error, RecordStatsError):
        return CallRefusal(recordstats_status(error), error.detail)
    if isinstance(error, ValidationError):
        return CallRefusal(HTTPStatus.UNPROCESSABLE_ENTITY, str(error))
    logger.error("Agent call failed", extra={"action": action}, exc_info=error)
    return CallFailure(f"{action} failed: internal error")


def _call_sync[T](
    deps: TurnDeps,
    fn: Callable[[Session, Access], T],
    action: str,
    *,
    write: bool,
) -> T:
    with turn_scope(deps.user_id, deps.project_id, action=action, write=write) as (
        db,
        access,
    ):
        return fn(db, access)


async def call[T](
    deps: TurnDeps,
    fn: Callable[[Session, Access], T],
    *,
    action: str,
    write: bool = True,
) -> T:
    """Run the sync service `fn` on its own session in a thread.

    ``action`` names the call in an admin-override audit, ``write`` marks it one.
    Raises `CallRefusal` or `CallFailure`.
    """
    try:
        return await asyncio.to_thread(_call_sync, deps, fn, action, write=write)
    except CallError:
        raise
    except Exception as e:
        raise _classify(e, action) from e


async def acall[T](
    deps: TurnDeps,
    fn: Callable[[Session, Access], Awaitable[T]],
    *,
    action: str,
    write: bool = True,
) -> T:
    """`call` for an async service: the session lives on the event loop."""
    try:
        with turn_scope(deps.user_id, deps.project_id, action=action, write=write) as (
            db,
            access,
        ):
            return await fn(db, access)
    except CallError:
        raise
    except Exception as e:
        raise _classify(e, action) from e


async def save_changes(deps: TurnDeps) -> None:
    """Store what the turn changed so far, for a commit made while it runs."""
    record = deps.turn_changes.to_record()
    await call(
        deps,
        lambda db, access: save_record(db, access, deps.message_id, record),
        action="save_changes",
    )


def session_of(db: Session, deps: TurnDeps) -> TurnSession:
    """Return the turn's agent session row on `db`."""
    return load_turn_session(db, deps.session_id)


def uuid_arg(value: str, name: str) -> uuid.UUID:
    """Return a model-supplied id as a UUID, else the refusal a bad id earned.

    The refusal is the one a bad path or body id earned.
    """
    try:
        return uuid.UUID(value)
    except ValueError as e:
        raise CallRefusal(
            HTTPStatus.UNPROCESSABLE_ENTITY, f"{name} is not a valid id: {value!r}"
        ) from e


async def result(deps: TurnDeps, awaitable: Awaitable[BaseModel]) -> dict[str, Any]:
    """Return the JSON object a service call answers.

    Or the policy's `{"error": ...}`.
    """
    try:
        return (await awaitable).model_dump(mode="json")
    except CallError as e:
        return await error_result(deps, e)


def live_run_error(e: CallRefusal) -> str | None:
    """Return a live run's refusal of a workdir write with what to do, else None."""
    run_id = e.body.get("run_id")
    if run_id is None:
        return None
    return (
        f"{e.detail}. Call cancel_run({run_id}) if this session dispatched it, "
        "otherwise ask the user to cancel it from the run page or wait."
    )


async def error_result(deps: TurnDeps, error: CallError) -> dict[str, Any]:
    """Return the `{"error": ...}` result the policy gives a failed or refused call."""
    if error.code == ErrorCode.WORKFLOW_NOT_READY:
        return await workflow_not_ready(deps)
    return {"error": str(error)}


async def workflow_not_ready(deps: TurnDeps) -> dict[str, Any]:
    """Return the shared not-ready result, read live off the workflow status."""
    try:
        status = await acall(
            deps,
            lambda _db, access: workflow_status(access.project),
            action="workflow_status",
            write=False,
        )
    except CallError as e:
        return {"error": f"Could not read the workflow status: {e}"}
    if status.status == "failed":
        return {"error": f"workflow source fill failed: {status.error}"}
    if status.status == "ready":
        return {"error": "workflow source just landed, retry the call"}
    if status.status == "absent":
        return {"error": status.error}
    return {"error": TREE.render("template-not-ready")}
