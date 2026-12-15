"""The exec family: code and file tools in the project directory, plus `dry_run`.

The `_impl` functions are the bodies the diagnostician subagent narrows.
"""

import re
import shlex
import uuid
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import Annotated, Any

from pydantic import Field
from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.toolsets import FunctionToolset

from knowledge import Knowledge, KnowledgeError
from knowledge.quantities import (
    ANALYSIS_DIR,
    EXTRACTION_FILE,
    Quantity,
    Recipe,
    extraction_script,
)
from pypsa_app.backend.agent import calls, effects, family
from pypsa_app.backend.agent.calls import CallError, CallRefusal
from pypsa_app.backend.agent.deps import Exec, TurnDeps
from pypsa_app.backend.errors import ErrorCode
from pypsa_app.backend.services.agent import files as agent_files
from pypsa_app.backend.services.agent import turn_actions
from pypsa_app.backend.services.metering.exec_calls import record_exec_call
from pypsa_app.backend.services.projects.workdir import write_workdir_file
from pypsa_app.backend.utils.uploads import max_upload_bytes
from runner.calls.call import Call, ExecResult, JobClass, collect
from runner.errors import ExecutorError, RuntimeUnavailableError, TransportError
from runner.snakemake_args import SnakemakeArgsError, parse_client_args, render

toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="exec")


def available(deps: TurnDeps) -> bool:
    """The exec tools show only on a turn with code execution."""
    return deps.exec is not None


instructions = family.instructions(toolset, available)


async def _require_project_dir(deps: TurnDeps) -> tuple[Exec, Path]:
    """The exec surface and project directory, or a retryable error for the model."""
    if deps.exec is None:  # pragma: no cover, the family is hidden without exec
        msg = "Code execution is disabled."
        raise ModelRetry(msg)
    root = Path(deps.project.workdir)
    # Keeps the write tools from creating the workdir before clone_workflow does.
    if not root.is_dir():  # noqa: ASYNC240 one stat, no I/O worth a thread
        result = await calls.workflow_not_ready(deps)
        raise ModelRetry(result["error"])
    return deps.exec, root


async def _live_run(deps: TurnDeps) -> str | None:
    """The project's live run id, or None when idle, `CallError` on a failed lookup."""
    live = await calls.call(
        deps,
        lambda db, _access: turn_actions.session_live_run(
            db, calls.session_of(db, deps)
        ),
        action="live_run",
        write=False,
    )
    return None if live.run_id is None else str(live.run_id)


async def _live_run_or_error(deps: TurnDeps) -> str | dict[str, Any] | None:
    """`_live_run`, or the `{"error": ...}` tool result when the lookup fails."""
    try:
        return await _live_run(deps)
    except CallError as e:
        return await calls.error_result(deps, e)


def _exec_result(result: ExecResult) -> dict[str, Any]:
    return result.model_dump()


async def _run_exec(
    deps: TurnDeps,
    surface: Exec,
    argv: list[str],
    root: Path,
    *,
    timeout: int | None = None,  # noqa: ASYNC109 asyncio, not trio/anyio
    job: JobClass = "tool",
    stdin: str | None = None,
) -> dict[str, Any]:
    """Run one exec-tool command, executor and host failures as `{"error": ...}`.

    `timeout` defaults to the tool-call timeout.
    """
    # Mode is fixed at queue time, a run dispatched during the wait does not flip it.
    live = await _live_run_or_error(deps)
    if isinstance(live, dict):
        return live
    policy = deps.project.policy(workdir_readonly=live is not None)
    try:
        result = await collect(
            surface.executor,
            Call(
                argv=argv,
                cwd=root,
                timeout=timeout if timeout is not None else surface.config.timeout,
                output_cap=surface.config.output_cap,
                job=job,
                stdin=stdin,
                policy=policy,
            ),
        )
    except ExecutorError as e:
        return {"error": e.detail}
    except (RuntimeUnavailableError, TransportError) as e:
        return {"error": str(e)}
    await record_exec_call(job, result, str(uuid.uuid4()))
    return _exec_result(result)


async def dry_run_impl(
    deps: TurnDeps,
    targets: list[str] | None = None,
    configfile: str | None = None,
    extra_args: list[str] | None = None,
) -> dict[str, Any]:
    """Dry-run snakemake locally in the project directory."""
    try:
        parsed = parse_client_args(extra_args)
    except SnakemakeArgsError as e:
        return {"error": str(e)}
    surface, root = await _require_project_dir(deps)
    # Targets join the positionals, rendering in one `--` group after any nargs flag.
    parsed = replace(parsed, positionals=(*parsed.positionals, *(targets or ())))
    try:
        ref = await surface.envs.ensure_env(str(root))
    except ExecutorError as e:
        return {"error": e.detail}
    except (RuntimeUnavailableError, TransportError) as e:
        return {"error": str(e)}
    argv = [
        surface.executor.pixi,
        "run",
        "--manifest-path",
        ref.manifest_path,
        "--no-install",
        "snakemake",
        "-n",
        *(["--configfile", configfile] if configfile else []),
        *render(parsed),
    ]
    return await _run_exec(
        deps,
        surface,
        argv,
        root,
        timeout=surface.config.dryrun_timeout,
        job="dryrun",
    )


_SHELL_OPERATORS = "();<>|&\n"
_SUBSTITUTION = re.compile(r"\$\(([^()]*)\)|`([^`]*)`")
# Input the tokenizer cannot classify like the shell: a comment, or a quoted word
# of operators only (`'>'` reads as a redirect once shlex drops its quotes).
_UNPARSED = re.compile(r"#|(['\"])[();<>|&]+\1")
_SHORT_CLUSTER = re.compile(r"-[A-Za-z]{2,}")
# Snakemake 9's value-less short flags (`p k f F` as in runner/snakemake_args.py
# `_SHORT_SWITCHES`); `-q` takes only optional choices, so a glued letter fails parsing.
_DRY_RUN_CLUSTER = frozenset("npqkfF")
# Programs that only read or print their arguments: `grep snakemake log` runs nothing.
_TEXT_READERS = frozenset(
    [
        "cat",
        "echo",
        "egrep",
        "fgrep",
        "grep",
        "head",
        "less",
        "ls",
        "printf",
        "rg",
        "tail",
        "wc",
        "which",
    ]
)
_DRY_RUN_FLAGS = frozenset(
    {
        "-n",
        "--dry-run",
        "--dryrun",
        "--lint",
        "--dag",
        "--unlock",
        "--version",
        "--help",
    }
)


def _is_dry_run_flag(token: str) -> bool:
    """True for a dry-run-class flag, with `=value` or as a value-less short cluster."""
    flag = token.split("=", 1)[0]
    if flag in _DRY_RUN_FLAGS or flag.startswith("--list"):
        return True
    return (
        _SHORT_CLUSTER.fullmatch(token) is not None
        and "n" in token
        and set(token[1:]) <= _DRY_RUN_CLUSTER
    )


def _shell_commands(line: str) -> list[tuple[list[str], list[str]]]:
    """Each command of `line` as (its words, its words minus redirect operands).

    Quoted separators stay inside their word, a redirect like `2>&1` inside its command.
    """
    lex = shlex.shlex(line, posix=True, punctuation_chars=_SHELL_OPERATORS)
    lex.whitespace = " \t\r"
    lex.whitespace_split = True
    lex.commenters = ""
    commands: list[tuple[list[str], list[str]]] = [([], [])]
    operand = False
    for token in lex:
        if token and set(token) <= set(_SHELL_OPERATORS):
            operand = "<" in token or ">" in token
            if not operand:
                commands.append(([], []))
            continue
        commands[-1][0].append(token)
        if not operand:
            commands[-1][1].append(token)
        operand = False
    return [c for c in commands if c[0]]


def _is_reader(args: list[str]) -> bool:
    """True when the command only reads or prints, `rg` only without `--pre`."""
    if not args or PurePosixPath(args[0]).name not in _TEXT_READERS:
        return False
    return PurePosixPath(args[0]).name != "rg" or not any(
        a == "--pre" or a.startswith("--pre=") for a in args
    )


def _is_foreground_snakemake(command: str) -> bool:
    """True when any snakemake command on the line lacks its own dry-run-class flag."""
    for m in _SUBSTITUTION.finditer(command):
        if _is_foreground_snakemake(m.group(1) or m.group(2) or ""):
            return True
    # Fail closed: unparsed or unbalanced input naming snakemake is refused.
    if _UNPARSED.search(command):
        return "snakemake" in command
    try:
        commands = _shell_commands(command)
    except ValueError:
        return "snakemake" in command
    for words, args in commands:
        if _is_reader(args):
            continue
        # Any word's filename, split at spaces and `=`, so `sh -c "snakemake ..."`
        # and `rg --pre=snakemake` are caught too.
        if not any(
            PurePosixPath(w).name == "snakemake"
            for t in words
            for w in re.split(r"[\s=]", t)
        ):
            continue
        # A flag counts only as an option, never as an operand or after `--`.
        options = args[: args.index("--")] if "--" in args else args
        if not any(_is_dry_run_flag(t) for t in options):
            return True
    return False


async def run_shell_impl(deps: TurnDeps, command: str) -> dict[str, Any]:
    """Run a shell command with the project dir as working directory."""
    surface, root = await _require_project_dir(deps)
    if _is_foreground_snakemake(command):
        return {
            "error": "Refusing to run a full snakemake workflow in the shell. "
            "Validate with the dry_run tool and dispatch with run_config."
        }
    return await _run_exec(deps, surface, ["/bin/sh", "-c", command], root)


async def _read(deps: TurnDeps, path: str, limit: int) -> bytes:
    """A visible project file's first `limit` bytes, a refusal as a `ModelRetry`."""
    try:
        return await calls.acall(
            deps,
            lambda db, access: agent_files.read_project_file(db, access, path, limit),
            action="read_file",
            write=False,
        )
    except CallRefusal as e:
        raise ModelRetry(e.detail) from e
    except CallError as e:
        msg = f"Could not read {path!r}: {e}"
        raise ModelRetry(msg) from e


async def _write(deps: TurnDeps, path: str, content: str, action: str) -> str | None:
    """Write through the workdir service: None on success, else the live-run error.

    Any other refusal is a `ModelRetry`, so the model picks a different path.
    """
    try:
        await calls.call(
            deps,
            lambda db, access: write_workdir_file(db, access, path, content),
            action=action,
        )
    except CallRefusal as e:
        if e.code == ErrorCode.WORKFLOW_NOT_READY:
            raise ModelRetry((await calls.workflow_not_ready(deps))["error"]) from e
        run_id = e.body.get("run_id")
        if run_id is None:
            raise ModelRetry(e.detail) from e
        return (
            f"{e.detail}. Call cancel_run({run_id}) if this session dispatched it, "
            "otherwise ask the user to cancel it from the run page or wait."
        )
    return None


async def read_file_impl(deps: TurnDeps, path: str) -> str:
    """Read a project-dir file, capped at the configured output size."""
    surface, _ = await _require_project_dir(deps)
    cap = surface.config.output_cap
    # read one byte past the cap so a huge artifact never goes fully resident
    data = await _read(deps, path, cap + 1)
    if len(data) > cap:
        return data[:cap].decode(errors="replace") + "...[truncated]"
    return data.decode(errors="replace")


async def edit_file_impl(
    deps: TurnDeps, path: str, old_string: str, new_string: str
) -> dict[str, Any]:
    """Replace the single occurrence of old_string in a project-dir file."""
    await _require_project_dir(deps)
    limit = max_upload_bytes()
    data = await _read(deps, path, limit + 1)
    if len(data) > limit:
        msg = f"{path} is too large to edit, use write_file or a script"
        raise ModelRetry(msg)
    try:
        content = data.decode()
    except UnicodeDecodeError as err:
        msg = f"{path} is not UTF-8 text, use write_file or a script"
        raise ModelRetry(msg) from err
    count = content.count(old_string)
    if count == 0:
        msg = f"old_string not found in {path}"
        raise ModelRetry(msg)
    if count > 1:
        msg = f"old_string is not unique in {path} ({count} matches), add more context"
        raise ModelRetry(msg)
    if error := await _write(
        deps, path, content.replace(old_string, new_string), "edit_file"
    ):
        return {"error": error}
    return {"path": path, "replacements": 1}


@effects.tool(toolset, touches=frozenset({"workdir", "networks"}))
async def run_python(ctx: RunContext[TurnDeps], script: str) -> dict[str, Any]:
    """Run a Python script in the project dir. Returns stdout, stderr and exit code.

    Run outputs and data files in the project are read-only links into the store, so
    code that changes one must write a new file instead of editing in place."""
    surface, root = await _require_project_dir(ctx.deps)
    return await _run_exec(
        ctx.deps, surface, [surface.config.python, "-"], root, stdin=script
    )


@effects.tool(toolset, touches=frozenset({"workdir", "networks"}))
async def run_shell(ctx: RunContext[TurnDeps], command: str) -> dict[str, Any]:
    """Run a shell command in the project dir. Returns stdout, stderr and exit code.

    Run outputs and data files in the project are read-only links into the store, so
    code that changes one must write a new file instead of editing in place."""
    return await run_shell_impl(ctx.deps, command)


@effects.tool(toolset, touches=frozenset())
async def dry_run(
    ctx: RunContext[TurnDeps],
    targets: list[str] | None = None,
    configfile: str | None = None,
    extra_args: list[str] | None = None,
) -> dict[str, Any]:
    """Run a local snakemake dry run of the project checkout.

    Returns stdout, stderr and exit code. extra_args are extra snakemake CLI
    flags. Repeated --set-resources, --set-threads, --set-scatter,
    --set-resource-scopes and --config merge per key, the last value per key
    wins. Destructive or state-faking flags (--unlock, --delete-*-output,
    --cleanup-*, --touch, --dry-run/-n, --directory) are refused.
    --profile, --workflow-profile, --executor, --configfile and --logger are
    set by the app and refused too; pass a config file through configfile.
    Dispatch the run with run_config.
    """
    return await dry_run_impl(ctx.deps, targets, configfile, extra_args)


@effects.tool(toolset, touches=frozenset({"workdir"}))
async def read_file(ctx: RunContext[TurnDeps], path: str) -> str:
    """Read a file from the project dir. The path is relative to its root."""
    return await read_file_impl(ctx.deps, path)


@effects.tool(toolset, touches=frozenset({"workdir"}))
async def write_file(
    ctx: RunContext[TurnDeps], path: str, content: str
) -> dict[str, Any]:
    """Write a file in the project dir. The path is relative to its root."""
    await _require_project_dir(ctx.deps)
    if error := await _write(ctx.deps, path, content, "write_file"):
        return {"error": error}
    return {"path": path, "bytes_written": len(content.encode())}


@effects.tool(toolset, touches=frozenset({"workdir"}))
async def edit_file(
    ctx: RunContext[TurnDeps], path: str, old_string: str, new_string: str
) -> dict[str, Any]:
    """Replace one exact, unique occurrence of old_string in a project-dir file."""
    return await edit_file_impl(ctx.deps, path, old_string, new_string)


def _recipes_for(
    knowledge: Knowledge, asked: list[str], implied: tuple[str, ...]
) -> tuple[list[Quantity], list[Recipe], list[str]]:
    """The quantities to extract with their recipes, and the implied ones without.

    `asked` ids must each have the model's recipe; `implied` ones (a script's own
    list) are skipped when they have none. A recipe's `requires` come along.
    """
    recipes = {recipe.id: recipe for recipe in knowledge.recipes()}
    wanted: list[str] = []
    for slug in asked:
        knowledge.quantity(slug)
        if slug not in recipes:
            msg = (
                f"{knowledge.model or 'No model'} has no recipe for {slug}; "
                "get_quantity says how a quantity is defined"
            )
            raise KnowledgeError(msg)
        wanted.append(slug)
    absent = [slug for slug in implied if slug not in recipes]
    wanted.extend(slug for slug in implied if slug in recipes)
    queue = list(wanted)
    while queue:
        slug = queue.pop()
        needs = [n for n in recipes[slug].requires if n not in wanted]
        gone = [n for n in needs if n not in recipes]
        if gone:
            msg = f"The recipe for {slug} requires {', '.join(gone)}, which has none"
            raise KnowledgeError(msg)
        wanted.extend(needs)
        queue.extend(needs)
    chosen = [recipe for slug, recipe in recipes.items() if slug in wanted]
    quantities = [q for q in knowledge.quantities() if q.id in wanted]
    return quantities, chosen, absent


async def copy_analysis_code_impl(
    deps: TurnDeps, method_id: str | None, quantity_ids: list[str]
) -> dict[str, Any]:
    """Write a method's program and the quantity extraction into the project."""
    knowledge = deps.knowledge
    if knowledge is None:
        msg = "This turn has no knowledge base, so there is no card code to copy."
        raise ModelRetry(msg)
    if method_id is None and not quantity_ids:
        msg = "Name a method, quantities or both."
        raise ModelRetry(msg)
    await _require_project_dir(deps)
    files: dict[str, str] = {}
    commands: list[str] = []
    found: dict[str, Any] = {}
    with family.model_facing():
        script = None if method_id is None else knowledge.method_script(method_id)
        if method_id is not None and script is None:
            msg = f"The method {method_id} has no program; follow its card instead."
            raise ModelRetry(msg)
        quantities, recipes, absent = _recipes_for(
            knowledge, quantity_ids, () if script is None else script.quantities
        )
        if recipes:
            path = f"{ANALYSIS_DIR}/{EXTRACTION_FILE}"
            files[path] = extraction_script(knowledge.driver(), recipes, quantities)
            ids = ",".join(q.id for q in quantities)
            commands.append(
                f"python {path} --files <solved files or a glob> --quantities {ids}"
            )
            found["recipes"] = [
                {"id": r.id, "how": r.how, "caveats": list(r.caveats)} for r in recipes
            ]
    if script is not None:
        path = f"{ANALYSIS_DIR}/{script.file}"
        files[path] = script.text
        commands.append(
            f"python {path} --quantities {ANALYSIS_DIR}/quantities "
            f"--inputs {ANALYSIS_DIR}/inputs.json --out {ANALYSIS_DIR}/results"
        )
        found["inputs_file"] = f"{ANALYSIS_DIR}/inputs.json"
        found["inputs"] = dict(script.inputs)
    if absent:
        found["no_recipe"] = absent
        why = (
            f"{knowledge.model} has no recipe for"
            if knowledge.model
            else "No model is bound, so there is no recipe for"
        )
        found["note"] = (
            f"{why} {', '.join(absent)}; the program needs these tables under "
            f"{ANALYSIS_DIR}/quantities."
        )
    written: list[dict[str, Any]] = []
    for path, content in files.items():
        if error := await _write(deps, path, content, "copy_analysis_code"):
            return {"error": error, "written": written}
        written.append({"path": path, "bytes_written": len(content.encode())})
    return {"written": written, "commands": commands, **found}


@effects.tool(toolset, touches=frozenset({"workdir"}))
async def copy_analysis_code(
    ctx: RunContext[TurnDeps],
    method_id: str | None = None,
    quantity_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Copy the knowledge base's own analysis code into the project, unchanged.

    With `method_id`, the method's program is written to `analysis/<file>` as
    shipped, together with the extraction of the quantities it reads. With
    `quantity_ids`, `analysis/extract_quantities.py` is written: the model's
    driver and the recipe of each named quantity. Both may be given; the
    extraction then covers the union.

    `written` lists the files, `commands` the command line of each: run them
    with `run_shell` as given, the extraction first. `recipes` says how each
    quantity is read, with any `--arg key=value` its recipe needs on the
    extraction's command line and the caveats to pass on with the numbers. The
    program reads its settings from `inputs_file`, which you write from the
    user's answers: `inputs` says which settings each answer's key sets, and
    a setting left out keeps the program's default. Never retype or edit the
    copied code; a number it does not compute is not part of the method.

    Args:
        method_id: A method whose `get_method` result carries `script`.
        quantity_ids: Quantity ids, as a topic card or `find_runs` names them.
    """
    return await copy_analysis_code_impl(ctx.deps, method_id, quantity_ids or [])


def _fetched_line(f: agent_files.FetchedPath) -> str:
    line = f"{f.path}: {f.state}, {f.files} files"
    if f.size is not None:
        line += f", {f.size} bytes"
    if f.detail:
        line += f" ({f.detail})"
    return line


@effects.tool(toolset, touches=frozenset({"workdir"}))
async def fetch_files(
    ctx: RunContext[TurnDeps],
    paths: Annotated[list[str], Field(max_length=agent_files.MAX_FETCH_PATHS)],
) -> str:
    """Bring cluster-only files into the hub tier, one line per path.

    A path is a file or a directory. A directory reports its file count, the size
    sum and its worst state: live, missing, present.
    """
    surface, _ = await _require_project_dir(ctx.deps)
    try:
        fetched = await calls.acall(
            ctx.deps,
            lambda db, access: agent_files.fetch_project_files(db, access, paths),
            action="fetch_files",
        )
    except CallRefusal as e:
        raise ModelRetry(e.detail) from e
    except CallError as e:
        msg = f"Could not fetch {paths!r}: {e}"
        raise ModelRetry(msg) from e
    out = "\n".join(_fetched_line(f) for f in fetched)
    cap = surface.config.output_cap
    return out if len(out) <= cap else out[:cap] + "...[truncated]"
