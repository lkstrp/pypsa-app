"""The rules a graph must pass at boot, and the error that names every broken one."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class Rule(StrEnum):
    NODE_FILE = "node-file"
    UNIQUE_IDS = "unique-ids"
    EDGE_TARGET = "edge-target"
    ENTRY = "entry"
    MAIN_BRANCH = "main-branch"
    REACHES_REPORT = "reaches-report"
    BLOCKING_SPAWN = "blocking-spawn"
    SCOPE_KEY = "scope-key"
    PROSE_FILE = "prose-file"
    REPORT_MAPPING = "report-mapping"


class Violation(BaseModel):
    """One broken rule, named by node id, or by file stem when no node exists."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    rule: Rule
    node: str
    detail: str

    def __str__(self) -> str:
        return f"{self.node}: [{self.rule}] {self.detail}"


class GraphError(Exception):
    """A graph that fails to load, with every violation found."""

    def __init__(self, violations: tuple[Violation, ...]) -> None:
        super().__init__("\n".join(str(v) for v in violations))
        self.violations = violations


class Refusal(StrEnum):
    """Why the engine refused a call, so callers branch on the reason, not the text."""

    NOT_ENTRY = "not-entry"
    NOT_AN_EDGE = "not-an-edge"
    CONDITION_FALSE = "condition-false"
    FIELDS_MISMATCH = "fields-mismatch"
    STEP_CLOSED = "step-closed"
    STEP_WAITING = "step-waiting"
    BLOCKED_BY_SIDE_BRANCH = "blocked-by-side-branch"
    SCOPE_KEY_UNDECLARED = "scope-key-undeclared"
    MAIN_CANNOT_REPORT = "main-cannot-report"
    NOT_REPORTABLE = "not-reportable"
    NOT_SPAWNER = "not-spawner"
    MAIN_CANNOT_END = "main-cannot-end"
    BRANCH_CLOSED = "branch-closed"
    NOTHING_TO_WAIT_FOR = "nothing-to-wait-for"
    NOT_WAITING = "not-waiting"
    NOT_WAITING_FOR_EVENT = "not-waiting-for-event"
    NON_FINITE = "non-finite"
    FACT_UNDECLARED = "fact-undeclared"
    NO_FACT_PROVIDER = "no-fact-provider"


class Refused(Exception):  # noqa: N818 - the name is part of the interface
    """A call the engine refused. It changed nothing, and `refusal` says why."""

    def __init__(self, refusal: Refusal, detail: str) -> None:
        super().__init__(f"{refusal}: {detail}")
        self.refusal = refusal
