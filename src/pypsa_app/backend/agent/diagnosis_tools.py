"""The `diagnosis` family: the tools of the diagnosis node."""

from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import effects, exec_tools, family, runs_tools
from pypsa_app.backend.agent.deps import TurnDeps

toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="diagnosis")

available = exec_tools.available

instructions = family.instructions(toolset, available)


@effects.tool(toolset, touches=frozenset())
async def get_run_status(
    ctx: RunContext[TurnDeps], run_id: str, job: int | None = None
) -> dict[str, Any]:
    """Return a run's status, error and failed jobs with their tracebacks.

    `job` (a snakemake job id) adds `job_log`, that job's console lines from the
    last 8 MiB of the console, at most 64 KiB.
    """
    return await runs_tools.get_run_status_impl(ctx.deps, run_id, job=job, passive=True)


@effects.tool(toolset, touches=frozenset())
async def read_file(ctx: RunContext[TurnDeps], path: str) -> str:
    """Read a project-dir file."""
    return await exec_tools.read_file_impl(ctx.deps, path)


@effects.tool(toolset, touches=frozenset({"workdir", "networks"}))
async def run_shell(ctx: RunContext[TurnDeps], command: str) -> dict[str, Any]:
    """Run a shell command in the project dir (git log, git show, grep)."""
    return await exec_tools.run_shell_impl(ctx.deps, command)


@effects.tool(toolset, touches=frozenset({"workdir"}))
async def edit_file(
    ctx: RunContext[TurnDeps],
    path: str,
    old_string: str,
    new_string: str,
) -> dict[str, Any]:
    """Replace the single occurrence of old_string in a project-dir file."""
    return await exec_tools.edit_file_impl(ctx.deps, path, old_string, new_string)


@effects.tool(toolset, touches=frozenset({"workdir"}))
async def dry_run(
    ctx: RunContext[TurnDeps],
    targets: list[str] | None = None,
    configfile: str | None = None,
    extra_args: list[str] | None = None,
) -> dict[str, Any]:
    """Dry-run snakemake in the project dir to validate a config change."""
    return await exec_tools.dry_run_impl(ctx.deps, targets, configfile, extra_args)
