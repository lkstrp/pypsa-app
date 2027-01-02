"""The runs family, dispatching, watching and cancelling, no exec needed."""

from typing import Annotated, Any

from pydantic import Field
from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import calls, effects, family
from pypsa_app.backend.agent.calls import CallError
from pypsa_app.backend.agent.deps import TurnDeps, halt_turn
from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.services import boards
from pypsa_app.backend.services.assistant import turn_actions
from pypsa_app.backend.services.assistant.turn_sink import MonitorsChanged
from pypsa_app.backend.services.boards.kinds import project_run
from pypsa_app.backend.services.runs.folder import run_folder_of
from runner.snakemake_args import SnakemakeArgsError, parse_client_args

toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="runs")


def available(deps: TurnDeps) -> bool:
    """Show the run tools on every turn."""
    del deps
    return True


instructions = family.instructions(toolset, available)


# A run past one of these never moves again.
_TERMINAL_RUN_STATUSES = frozenset({"COMPLETED", "FAILED", "CANCELLED", "CRASHED"})


def _compare_section(db: Any, access: Any, run_id: str) -> dict[str, Any]:
    subject, board, unconverted = boards.compare_view(db, access, run_id)
    section = {
        "members": [
            {"id": m.id, "label": m.label, "scenario": m.scenario, "horizon": m.horizon}
            for m in subject.members
        ],
        "board": [{"entry_id": f.entry_id, "title": f.title} for f in board.figures],
        "unconverted": unconverted,
    }
    if subject.over_limit:
        section["skipped"] = "TOO_MANY_MEMBERS"
    return section


def _inputs_section(db: Any, access: Any, run_id: str) -> dict[str, Any]:
    run = project_run(db, access.project, run_id)
    folder = run_folder_of(run)
    section: dict[str, Any] = {"run_folder": folder, "board": []}
    if folder is None:
        return section
    try:
        figures = boards.board(db, access, "inputs", folder).figures
    except NotFoundError:
        return section
    section["board"] = [
        {"entry_id": f.entry_id, "title": f.title, "origin": f.origin} for f in figures
    ]
    return section


async def get_run_status_impl(
    deps: TurnDeps,
    run_id: str,
    *,
    log_lines: int = 0,
    job: int | None = None,
    passive: bool = False,
) -> dict[str, Any]:
    """Fetch a dispatched run's status from the app's records.

    A non-terminal status on a monitored run gets one free read per turn, then
    halts the turn. `passive` (a subagent's read) never halts.
    """
    try:
        view = await calls.call(
            deps,
            lambda db, access: turn_actions.session_run_view(
                db,
                access,
                calls.session_of(db, deps),
                calls.uuid_arg(run_id, "run_id"),
                log_lines=log_lines,
                job=job,
            ),
            action="get_run_status",
            write=False,
        )
    except CallError as e:
        return await calls.error_result(deps, e)
    body = view.model_dump(mode="json")
    try:
        body |= await calls.call(
            deps,
            lambda db, access: _inputs_section(
                db, access, str(calls.uuid_arg(run_id, "run_id"))
            ),
            action="get_run_status",
            write=False,
        )
    except CallError as e:
        return await calls.error_result(deps, e)
    if body.get("status") in _TERMINAL_RUN_STATUSES:
        try:
            body["compare"] = await calls.call(
                deps,
                lambda db, access: _compare_section(
                    db, access, str(calls.uuid_arg(run_id, "run_id"))
                ),
                action="get_run_status",
                write=False,
            )
        except CallError as e:
            return await calls.error_result(deps, e)
    else:
        if passive:
            body["hint"] = "the run has not finished, nothing to diagnose yet"
            return body
        server_run_id = body.get("run_id", run_id)
        armed = deps.monitors.armed if deps.monitors is not None else []
        monitor = next((m for m in armed if m.subject_id == server_run_id), None)
        if monitor is None:
            body["hint"] = f"call monitor({server_run_id}) to be woken when it settles"
        elif server_run_id in deps.run_reads:
            halt_turn(deps, f"run {monitor.name}")
        else:
            deps.run_reads.add(server_run_id)
            body["hint"] = (
                "the run is still going; act on this now, "
                "a second read of it ends the turn"
            )
    return body


@effects.tool(
    toolset,
    touches=frozenset({"runs", "session", "project-contents"}),
)
async def run_config(
    ctx: RunContext[TurnDeps],
    configfile: str,
    backend: str | None = None,
    targets: list[str] | None = None,
    extra_args: list[str] | None = None,
    reference: str | None = None,
) -> dict[str, Any]:
    """Dispatch a one-off run of a chosen workflow config through the app.

    Pick configfile from the project's config files: glob config/ and the root
    config YAMLs when exec is available, else use a path the user names.
    backend is a name from the backends listed in the context. Left out, the
    run uses the default. targets are snakemake targets.
    extra_args are extra snakemake CLI args. Repeated --set-resources,
    --set-threads, --set-scatter, --set-resource-scopes and --config merge per
    key, the last value per key wins, and the backend's defaults apply
    underneath. --cores and --jobs tune the run within the backend's
    allocation. Destructive or state-faking flags (--unlock, --delete-*-output,
    --cleanup-*, --touch, --dry-run/-n, --directory) are refused.
    --profile, --workflow-profile, --executor, --configfile and --logger are
    set by the app and refused too; pass a config file through configfile.
    reference is only for a study's run from the change stage, where it names
    the Katalog run the study starts from: the config keys that differ from
    that run's are checked before the run starts. From that stage extra_args
    takes no --config.
    Returns a run reference immediately while the run executes in the
    background. Never poll it, the session resumes on its own once the run
    settles.
    """
    try:
        parse_client_args(extra_args)
    except SnakemakeArgsError as e:
        return {"error": str(e)}
    try:
        await calls.save_changes(ctx.deps)
        created = await calls.acall(
            ctx.deps,
            lambda db, access: turn_actions.start_session_run(
                db,
                access,
                calls.session_of(db, ctx.deps),
                configfile=configfile,
                targets=targets,
                snakemake_args=extra_args,
                backend=backend,
                reference=reference,
            ),
            action="run",
        )
    except CallError as e:
        return await calls.error_result(ctx.deps, e)
    await ctx.deps.events.put(MonitorsChanged())
    ctx.deps.turn_changes.note_run(created.run_id)
    body = created.model_dump(mode="json")
    halt_turn(ctx.deps, f"run {body['name']}")
    return body


@effects.tool(toolset, touches=frozenset({"session"}))
async def monitor(
    ctx: RunContext[TurnDeps],
    subject_id: str,
    timeout: int | None = None,  # noqa: ASYNC109 seconds, wire field, not asyncio
) -> dict[str, Any]:
    """Arm a watch over a run.

    Use it for a run id learned some other way, e.g. one the user names. A run this
    session dispatched already carries its own monitor, never call this for one.
    timeout is in seconds, left out a run has none. Ends the turn, the session
    resumes once the watch fires.
    """
    try:
        subject = calls.uuid_arg(subject_id, "subject_id")
        armed = await calls.call(
            ctx.deps,
            lambda db, access: turn_actions.arm_session_monitor(
                db,
                access,
                calls.session_of(db, ctx.deps),
                subject_id=subject,
                timeout=timeout,
            ),
            action="monitor",
        )
    except CallError as e:
        return await calls.error_result(ctx.deps, e)
    await ctx.deps.events.put(MonitorsChanged())
    body = armed.model_dump(mode="json")
    halt_turn(ctx.deps, f"run {body['name']}")
    return body


@effects.tool(toolset, touches=frozenset())
async def get_run_status(
    ctx: RunContext[TurnDeps],
    run_id: str,
    log_lines: Annotated[int, Field(ge=0, le=200)] = 0,
    job: int | None = None,
) -> dict[str, Any]:
    """Fetch the status of a dispatched run by its id.

    A failed run lists every failed job's exception and traceback.
    `files_not_applied` lists files that changed in the project folder while the run
    was going, so the app kept the local version, null until the run's files are
    delivered. A live run also
    lists its running and recent jobs. `run_folder` names the run's folder, null
    when it has none, and `board` lists that folder's inputs board as entry_id,
    title, origin. A finished run's `compare` holds the `members` and `board` of its
    comparison, and `unconverted` lists its networks that are not in it yet: to
    compare those, open each with `describe_network` and read the status again once
    they are ready. `log_lines` (0-200) adds the console tail. `job` (a snakemake job
    id) adds `job_log`, that job's last 200 console lines, empty when it has none. A
    watched live run allows one read per turn.
    """
    return await get_run_status_impl(ctx.deps, run_id, log_lines=log_lines, job=job)


@effects.tool(toolset, touches=frozenset({"runs"}))
async def cancel_run(ctx: RunContext[TurnDeps], run_id: str) -> dict[str, Any]:
    """Cancel a run you started in this session by its id.

    Refused for a run the user or another session started. A run that already
    finished answers `cancelled: false` with its status. A run a worker holds
    answers `cancelling: true` and settles CANCELLED within a monitor tick plus
    its final settle.
    """
    try:
        cancelled = await calls.acall(
            ctx.deps,
            lambda db, access: turn_actions.cancel_session_run_action(
                db,
                access,
                calls.session_of(db, ctx.deps),
                calls.uuid_arg(run_id, "run_id"),
            ),
            action="cancel_run",
        )
    except CallError as e:
        return await calls.error_result(ctx.deps, e)
    return cancelled.model_dump(mode="json")
