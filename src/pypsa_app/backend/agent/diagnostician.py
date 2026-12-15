"""The diagnostician subagent: why a run failed, and a dry-run-checked config fix."""

import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field
from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import effects, exec_tools, runs_tools
from pypsa_app.backend.agent.subagents import (
    RegisteredSubagent,
    SubagentDeps,
    define,
    register,
)
from pypsa_app.backend.agent.tree import TREE
from pypsa_app.backend.schemas.study import Fix, RunJobCauseClass
from pypsa_app.backend.services.assistant.results import ConfigChange


class Diagnosis(BaseModel):
    """What went wrong with a run and, when it is a config matter, the fix."""

    run_id: str
    cause: str
    cause_class: RunJobCauseClass | None = None
    evidence: list[str] = Field(default_factory=list)
    fix: Fix | None = None
    dry_run_ok: bool = False
    dry_run_tail: str = ""
    plain_summary: str
    outcome: Literal["diagnosed"] = "diagnosed"


class NotDiagnosable(BaseModel):
    """The run cannot be diagnosed: it has not finished, or it does not exist."""

    outcome: Literal["not_diagnosable"]
    run_id: str
    status: str = ""
    reason: str


diagnostician_toolset: FunctionToolset[SubagentDeps] = FunctionToolset(
    id="diagnostician"
)


@effects.tool(diagnostician_toolset, touches=frozenset())
async def get_run_status(
    ctx: RunContext[SubagentDeps], run_id: str, job: int | None = None
) -> dict[str, Any]:
    """A run's status, error and failed jobs with their tracebacks.

    `job` (a snakemake job id) adds `job_log`, that job's console lines.
    """
    return await runs_tools.get_run_status_impl(
        ctx.deps.turn, run_id, job=job, passive=True
    )


@effects.tool(diagnostician_toolset, touches=frozenset())
async def read_file(ctx: RunContext[SubagentDeps], path: str) -> str:
    """Read a project-dir file."""
    return await exec_tools.read_file_impl(ctx.deps.turn, path)


@effects.tool(diagnostician_toolset, touches=frozenset({"workdir", "networks"}))
async def run_shell(ctx: RunContext[SubagentDeps], command: str) -> dict[str, Any]:
    """Run a shell command in the project dir (git status, git diff, grep)."""
    return await exec_tools.run_shell_impl(ctx.deps.turn, command)


def _config_id_error(config_id: str) -> dict[str, Any] | None:
    """The tool error for a `config_id` that is not an id: a name can be
    renamed away or reused, so the diagnostician never targets one."""
    try:
        uuid.UUID(config_id)
    except ValueError:
        return {"error": "pass the run's config_id from get_run_status, not a name"}
    return None


@effects.tool(diagnostician_toolset, touches=frozenset({"project-contents"}))
async def write_config(
    ctx: RunContext[SubagentDeps], config_id: str, changes: list[ConfigChange]
) -> dict[str, Any]:
    """Write changes to the run's project config draft: path (dotted), op (set or
    unset), value. Pass the run's `config_id` from get_run_status."""
    if (error := _config_id_error(config_id)) is not None:
        return error
    return await runs_tools.write_config_impl(
        ctx.deps.turn, config_id, changes, create=False
    )


@effects.tool(diagnostician_toolset, touches=frozenset())
async def dry_run(
    ctx: RunContext[SubagentDeps],
    targets: list[str] | None = None,
    configfile: str | None = None,
    extra_args: list[str] | None = None,
    config_id: str | None = None,
) -> dict[str, Any]:
    """Dry-run snakemake to validate a config change: pass `config_id`, the run's
    config id from get_run_status, to check its draft."""
    if config_id is not None and (error := _config_id_error(config_id)) is not None:
        return error
    return await exec_tools.dry_run_impl(
        ctx.deps.turn, targets, configfile, extra_args, config_id
    )


DIAGNOSTICIAN: RegisteredSubagent[Diagnosis | NotDiagnosable] = define(
    TREE,
    "diagnostician",
    output_type=[Diagnosis, NotDiagnosable],
    toolsets=[diagnostician_toolset],
    requires=(exec_tools.available,),
)
register(DIAGNOSTICIAN)
