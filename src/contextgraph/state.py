"""The state of a session, as plain JSON-able data.

Every model is frozen and strict, and holds no node class or callable, so a state
round-trips through JSON.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, JsonValue


class _State(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)


class StepStatus(StrEnum):
    ACTIVE = "active"
    WAITING = "waiting"
    CLOSED = "closed"


class WaitFor(StrEnum):
    USER = "user"
    EVENT = "event"
    BRANCH = "branch"


class Outcome(StrEnum):
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


class Via(StrEnum):
    START = "start"
    NEXT = "next"
    SPAWN = "spawn"


class Received(_State):
    """What a step got when it was entered."""

    via: Via
    fields: dict[str, JsonValue]
    note: str | None


class Report(_State):
    """How a branch ended, addressed to the step holding the branch."""

    branch_id: str
    outcome: Outcome
    fields: dict[str, JsonValue]
    note: str | None
    step_id: str
    """The step the report came from."""


class Step(_State):
    id: str
    branch_id: str
    node_id: str
    status: StepStatus
    wait: WaitFor | None
    received: Received
    thread: tuple[JsonValue, ...]
    events: tuple[JsonValue, ...]
    reports: tuple[Report, ...]
    values: dict[str, JsonValue]
    """What the step's tools recorded, under keys its node declares in `writes`."""


class Branch(_State):
    id: str
    parent_id: str | None
    spawning_step_id: str | None
    holder_id: str | None
    """The step the report lands on, None for main. A blocking call's is its spawner."""
    blocking: bool
    step_ids: tuple[str, ...]
    report: Report | None
    """None while the branch is open."""


class SessionState(_State):
    session_id: str
    branches: dict[str, Branch]
    steps: dict[str, Step]
    branch_counter: int = 0
    """How many branch ids were handed out, bar `main`."""
    step_counter: int = 0
    """How many step ids were handed out."""

    def issue_branch_id(self) -> tuple[str, SessionState]:
        """Return the next branch id, `main` first, and the state that spent it."""
        if not self.branches:
            return "main", self
        n = self.branch_counter + 1
        return f"b{n}", self.model_copy(update={"branch_counter": n})

    def issue_step_id(self) -> tuple[str, SessionState]:
        """Return the next step id and the state that spent it."""
        n = self.step_counter + 1
        return f"s{n}", self.model_copy(update={"step_counter": n})
