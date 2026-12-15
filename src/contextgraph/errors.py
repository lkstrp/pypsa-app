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
