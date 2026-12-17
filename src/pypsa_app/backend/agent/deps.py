"""Per-turn dependencies threaded through the agent's tools."""

import asyncio
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field

from knowledge import Knowledge, Policy
from pypsa_app.backend.agent.events import (
    MAX_CONCURRENT_DELEGATIONS,
    TREE_REQUEST_BUDGET,
    StreamEnd,
    TreeBudget,
)
from pypsa_app.backend.schemas.agent import StageNode
from pypsa_app.backend.schemas.exec import ExecConfig
from pypsa_app.backend.schemas.turn import (
    BackendInfo,
    ModelConfig,
    MonitorContext,
    ProjectDirInfo,
)
from pypsa_app.backend.services.assistant.stage import StagePlan
from pypsa_app.backend.services.assistant.turn_sink import TurnSignal
from runner.calls.executor import Executor
from runner.envstore import EnvSurface


@dataclass(frozen=True)
class Exec:
    """What code execution runs on: present on a turn exactly when exec is on."""

    config: ExecConfig
    executor: Executor
    envs: EnvSurface


@dataclass
class TurnDeps:
    """What a turn's tools run on, reaching the app through `calls`, never over HTTP."""

    user_id: uuid.UUID
    project_id: uuid.UUID
    session_id: uuid.UUID
    message_id: uuid.UUID
    project: ProjectDirInfo
    model: ModelConfig
    exec: Exec | None = None
    skills: set[str] = field(default_factory=set)
    knowledge: Knowledge | None = None
    policy: Policy | None = None
    # The rendered card index, built on the turn's first request; "" when empty.
    knowledge_index: str | None = None
    monitors: MonitorContext | None = None
    backends: list[BackendInfo] = field(default_factory=list)
    local_mode: bool = False
    halt: str | None = None
    # The report open in the focused tab of the current message, if any.
    focused_report_id: uuid.UUID | None = None
    # The rendered stage block, per turn.
    view_line: str | None = None
    stage: StageNode | None = None
    # 1-based position of the pane the user used last.
    focused_pane: int | None = None
    # True when the browser sent its stage, possibly empty, with control left on.
    arrange: bool = False
    # The layout the stage tools build over the turn, made on their first call.
    stage_plan: StagePlan | None = None
    run_reads: set[str] = field(default_factory=set)
    events: asyncio.Queue[TurnSignal | StreamEnd] = field(default_factory=asyncio.Queue)
    budget: TreeBudget = field(default_factory=lambda: TreeBudget(TREE_REQUEST_BUDGET))
    slots: asyncio.Semaphore = field(
        default_factory=lambda: asyncio.Semaphore(MAX_CONCURRENT_DELEGATIONS)
    )


type Gate = Callable[[TurnDeps], bool]


def halt_turn(deps: TurnDeps, reason: str) -> None:
    """Stop offering tools for the rest of the turn. First reason wins."""
    if deps.halt is None:
        deps.halt = reason
