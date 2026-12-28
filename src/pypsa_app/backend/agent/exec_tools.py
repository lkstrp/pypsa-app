"""The exec family: code and file tools in the project directory, plus `dry_run`.

The `_impl` functions are the bodies the diagnosis family narrows.
"""

import re
import uuid
from dataclasses import asdict, replace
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
from pypsa_app.backend.services.assistant import files as agent_files
from pypsa_app.backend.services.assistant import turn_actions
from pypsa_app.backend.services.metering.exec_calls import record_exec_call
from pypsa_app.backend.services.projects.attach import (
    SolvedFile,
    attach_registered_run,
)
from pypsa_app.backend.services.projects.source import prepare_source
from pypsa_app.backend.services.projects.workdir import write_workdir_file
from pypsa_app.backend.utils.text_edit import Ambiguous, NotFound, replace_once
from pypsa_app.backend.utils.uploads import max_upload_bytes
from runner import ExecutorError, RuntimeUnavailableError, TransportError
from runner.calls import Call, ExecResult, JobClass, collect
from runner.snakemake_args import SnakemakeArgsError, parse_client_args, render

toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="exec")


def available(deps: TurnDeps) -> bool:
    """Show the exec tools only on a turn with code execution."""
    return deps.exec is not None


instructions = family.instructions(toolset, available)


async def _require_project_dir(deps: TurnDeps) -> tuple[Exec, Path]:
    """Return the exec surface and project directory.

    Or a retryable error for the model.
    """
    if deps.exec is None:  # pragma: no cover, the family is hidden without exec
        msg = "Code execution is disabled."
        raise ModelRetry(msg)
    root = Path(deps.project.workdir)
    # Keeps the write tools from creating the workdir before the source fill does.
    if not root.is_dir():  # noqa: ASYNC240 one stat, no I/O worth a thread
        result = await calls.workflow_not_ready(deps)
        raise ModelRetry(result["error"])
    return deps.exec, root


async def _live_run(deps: TurnDeps) -> str | None:
    """Return the project's live run id, or None when idle.

    `CallError` on a failed lookup.
    """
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
    if deps.project.source_state != "filled":
        try:
            await calls.call(deps, prepare_source, action="prepare_source")
        except CallRefusal as e:
            return await calls.error_result(deps, e)
        except CallError as e:
            raise ModelRetry(str(e)) from e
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


# The guard parses no shell. A line naming snakemake passes only in one plain shape
# (`_plain_dry_run`) or as a pipeline of text readers without other shell syntax;
# anything else is refused and the agent uses the dry_run tool.
_MENTION = re.compile(r"(?<![\w.-])snakemake(?![\w.-])")
_SHELL_SYNTAX = re.compile(r"[;&|<>()$`'\"#\\\n\r]")
_PLAIN_WORD = re.compile(r"[\w./=,:+@%-]+")
_PIPE_READERS = frozenset(["grep", "head", "tail"])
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
    """Return True for a dry-run-class flag.

    It may come with `=value` or as a value-less short cluster.
    """
    flag = token.split("=", 1)[0]
    if flag in _DRY_RUN_FLAGS or flag.startswith("--list"):
        return True
    return (
        _SHORT_CLUSTER.fullmatch(token) is not None
        and "n" in token
        and set(token[1:]) <= _DRY_RUN_CLUSTER
    )


def _is_reader(words: list[str]) -> bool:
    """Return True when the command only reads or prints, `rg` only without `--pre`."""
    name = PurePosixPath(words[0]).name
    if name not in _TEXT_READERS:
        return False
    return name != "rg" or not any(
        w == "--pre" or w.startswith("--pre=") for w in words
    )


def _plain_dry_run(line: str) -> bool:
    """Return True for a dry-run snakemake command line.

    That is `[pixi run | timeout N] snakemake <plain words>` with a dry-run-class
    option, `2>&1` or `> file` redirects, and at most one `| grep/head/tail` pipe.
    """
    command, _, pipe = line.partition(" | ")
    if pipe:
        words = pipe.split(" ")
        if words[0] not in _PIPE_READERS or not all(
            _PLAIN_WORD.fullmatch(w) for w in words
        ):
            return False
    words = command.split(" ")
    wrapper = words[:2] == ["pixi", "run"] or (
        words[:1] == ["timeout"] and words[1:2] != [] and words[1].isdigit()
    )
    if wrapper:
        words = words[2:]
    if (
        not words
        or not _PLAIN_WORD.fullmatch(words[0])
        or PurePosixPath(words[0]).name != "snakemake"
    ):
        return False
    options: list[str] = []
    targets = False
    rest = iter(words[1:])
    for word in rest:
        if word == "2>&1":
            continue
        if word in (">", ">>", "2>", "2>>"):
            target = next(rest, "")
            if not _PLAIN_WORD.fullmatch(target) or target.startswith("-"):
                return False
            continue
        if not _PLAIN_WORD.fullmatch(word):
            return False
        # Words after `--` are targets, still checked as plain but never options.
        targets = targets or word == "--"
        if not targets:
            options.append(word)
    return any(_is_dry_run_flag(w) for w in options)


def _is_foreground_snakemake(command: str) -> bool:
    """Return True when the line names snakemake and is no plain dry run or reader."""
    if not _MENTION.search(command):
        return False
    if "\n" in command.strip() or "\r" in command:
        return True
    line = re.sub(r"[ \t]+", " ", command.strip())
    readers = [s.split(" ") for s in line.split(" | ")]
    if not _SHELL_SYNTAX.search(line.replace(" | ", " ")) and all(
        s[0] and _is_reader(s) for s in readers
    ):
        return False
    return not _plain_dry_run(line)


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
    """Return a visible project file's first `limit` bytes.

    A refusal is a `ModelRetry`.
    """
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


def _live_run_error(e: CallRefusal) -> str | None:
    """Return a live run's refusal of a workdir write with what to do, else None."""
    run_id = e.body.get("run_id")
    if run_id is None:
        return None
    return (
        f"{e.detail}. Call cancel_run({run_id}) if this session dispatched it, "
        "otherwise ask the user to cancel it from the run page or wait."
    )


async def _write(deps: TurnDeps, path: str, content: str, action: str) -> str | None:
    """Write through the workdir service: None on success, else the live-run error.

    Any other refusal or a failure is a `ModelRetry`, so the model can act on it.
    """
    try:
        await calls.call(
            deps,
            lambda db, access: write_workdir_file(
                db, access, path, content, turn_id=deps.message_id
            ),
            action=action,
        )
    except CallRefusal as e:
        if e.code == ErrorCode.WORKFLOW_NOT_READY:
            raise ModelRetry((await calls.workflow_not_ready(deps))["error"]) from e
        live = _live_run_error(e)
        if live is None:
            raise ModelRetry(e.detail) from e
        return live
    except CallError as e:
        msg = f"Could not write {path!r}: {e}"
        raise ModelRetry(msg) from e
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
    result = replace_once(content, old_string, new_string)
    if isinstance(result, NotFound):
        msg = f"old_string not found in {path}"
        raise ModelRetry(msg)
    if isinstance(result, Ambiguous):
        msg = (
            f"old_string is not unique in {path} ({result.count} matches), "
            "add more context"
        )
        raise ModelRetry(msg)
    if error := await _write(deps, path, result, "edit_file"):
        return {"error": error}
    return {"path": path, "replacements": 1}


@effects.tool(toolset, touches=frozenset({"workdir", "networks"}))
async def run_python(ctx: RunContext[TurnDeps], script: str) -> dict[str, Any]:
    """Run a Python script in the project dir. Returns stdout, stderr and exit code.

    Run outputs and data files in the project are read-only links into the store, so
    code that changes one must write a new file instead of editing in place.
    """
    surface, root = await _require_project_dir(ctx.deps)
    return await _run_exec(
        ctx.deps, surface, [surface.config.python, "-"], root, stdin=script
    )


@effects.tool(toolset, touches=frozenset({"workdir", "networks"}))
async def run_shell(ctx: RunContext[TurnDeps], command: str) -> dict[str, Any]:
    """Run a shell command in the project dir. Returns stdout, stderr and exit code.

    Run outputs and data files in the project are read-only links into the store, so
    code that changes one must write a new file instead of editing in place.
    """
    return await run_shell_impl(ctx.deps, command)


@effects.tool(toolset, touches=frozenset({"workdir"}))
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
    """Return the quantities to extract with their recipes.

    The implied ones come without.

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


_PLACEHOLDER = re.compile(r"\{[a-z_]+\}")


def _input_patterns(knowledge: Knowledge, run: str) -> list[str]:
    """Return the model's input files worth drawing as globs for one run.

    They come in card order.
    """
    patterns: list[str] = []
    for file in knowledge.input_files():
        window = file.query.get("window")
        windows = [window.get("file")] if isinstance(window, dict) else []
        for path in (file.path, *(w for w in windows if isinstance(w, str))):
            pattern = _PLACEHOLDER.sub("*", path.replace("{run}", run))
            if pattern not in patterns:
                patterns.append(pattern)
    return patterns


async def attach_run_impl(deps: TurnDeps, run: str) -> dict[str, Any]:
    """Bring one registered run's files into the project."""
    knowledge = deps.knowledge
    if knowledge is None or knowledge.model is None:
        msg = "This project has no model, so there is no registered run to bring in."
        raise ModelRetry(msg)
    await _require_project_dir(deps)
    model = knowledge.model
    with family.model_facing():
        entry = knowledge.run(run)
        patterns = _input_patterns(knowledge, run)
        reference = (run, knowledge.run_config_mapping(run))
    if entry.status != "solved" or not entry.files:
        msg = f"The run {run} is {entry.status} and has no solved files."
        raise ModelRetry(msg)
    files = [SolvedFile(path=f.path, size=f.size) for f in entry.files]
    try:
        attached = await calls.call(
            deps,
            lambda db, access: attach_registered_run(
                db, access, model, files, patterns, reference, deps.message_id
            ),
            action="attach_run",
        )
    except CallError as e:
        live = _live_run_error(e) if isinstance(e, CallRefusal) else None
        return {"error": live} if live else await calls.error_result(deps, e)
    return {"run": run, **asdict(attached)}


@effects.tool(toolset, touches=frozenset({"workdir", "networks"}))
async def attach_run(ctx: RunContext[TurnDeps], run: str) -> dict[str, Any]:
    """Bring a registered run's files into this project, at the paths `find_runs` gives.

    Do this for a run whose `files_in` is `instance` before reading it: code
    here sees only the project. Nothing is converted or downloaded and a run
    already in the project is left as it is. `networks` are the record paths
    now in the project, for `create_chart` and the Networks tab;
    `unconverted` are solved files that came without a record and convert in
    the background; `input_files` are the run's input files now in the project
    and `missing_inputs` the patterns of those this instance does not hold, so
    figures of them cannot be drawn. The files are read-only. `config_file` is
    the config the run was solved with, as a file a new run can start from.

    Args:
        run: A run's name from `find_runs`.
    """
    return await attach_run_impl(ctx.deps, run)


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
