"""Exec tools run and edit inside the session's project directory."""

import asyncio
import fcntl
import re
import shutil
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from pydantic_ai import ModelRetry
from sqlalchemy import Engine, event, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from knowledge import Registry
from knowledge.quantities import extraction_script
from pypsa_app.backend.agent import calls, exec_tools, knowledge_tools, runs_tools
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.models import (
    LedgerEntry,
    Meter,
    Project,
    ProjectRole,
    RunStatus,
)
from pypsa_app.backend.services.assistant import files as agent_files
from pypsa_app.backend.services.assistant import turn_actions
from pypsa_app.backend.services.assistant.turn_types import (
    ProjectDirInfo,
)
from pypsa_app.backend.services.metering.entries import UsageContext, usage_context
from pypsa_app.backend.services.projects import locks
from pypsa_app.backend.services.projects import publish as hub
from pypsa_app.backend.services.runs.compute.local import build_local_exec
from pypsa_app.backend.workdir import tree
from pypsa_app.backend.workdir.paths import no_source_detail, project_dir
from runner._errors import (
    EnvInstallError,
    ExecBudgetError,
    HostUnreachableError,
    RuntimeUnavailableError,
    TransportError,
)
from runner.calls._call import ExecResult
from runner.exechost.client import ExecHostClient
from tests.support.agent import (
    bare_deps,
    deps_for,
    local_exec,
    run_context,
)
from tests.support.agent_services import (
    stub_live_run,
    stub_service,
    stub_workflow,
)
from tests.support.fakes.envs import MANIFEST, FakeEnvs
from tests.support.fakes.executor import (
    BusyExecutor,
    RaisingExecutor,
    RecordingExecutor,
)
from tests.support.hubstore import hub_bucket
from tests.support.knowledge import (
    FIXTURE_TREE,
    METHOD_SCRIPT,
    add_method_script,
    fixture_knowledge,
)
from tests.support.pixi import write_fake_pixi
from tests.support.settings import settings_override
from tests.support.template import downloads_fail, source_state
from tests.support.users import add_member, add_user
from tests.support.workdir import add_live_run, put_file

LAZY = b"b" * 500
PROJECT_ID = "11111111-1111-1111-1111-111111111111"


def _project_path(deps: TurnDeps) -> Path:
    return Path(deps.project.workdir)


def _missing_project_deps(db, tmp_path: Path) -> TurnDeps:
    missing = ProjectDirInfo(
        project_id=PROJECT_ID,
        workflow_url="http://repo",
        workdir=str(tmp_path / "projects" / "missing"),
    )
    return deps_for(
        db,
        exec=local_exec(),
        project=missing,
    )


PIXI_PREFIX = ["pixi", "run", "--manifest-path", MANIFEST, "--no-install"]


@pytest.fixture
def bare(tmp_path: Path) -> TurnDeps:
    """Deps over a plain directory, for a refusal that comes before any service call."""
    workdir = tmp_path / "bare"
    workdir.mkdir()
    return bare_deps(
        project=ProjectDirInfo(
            project_id=PROJECT_ID, workflow_url="http://repo", workdir=str(workdir)
        ),
        exec=local_exec(executor=RecordingExecutor()),
    )


@pytest.fixture
def rec(deps: TurnDeps) -> RecordingExecutor:
    """The session's executor, swapped for one that records every call."""
    recorder = RecordingExecutor()
    deps.exec = replace(deps.exec, executor=recorder)
    return recorder


@pytest.mark.parametrize(
    ("status", "error", "message"),
    [
        pytest.param(
            "absent",
            "No source here.",
            "No source here.",
            id="before-the-workflow-exists",
        ),
        pytest.param(
            "failed",
            "bucket unreachable",
            "workflow source fill failed: bucket unreachable",
            id="fill-failed",
        ),
    ],
)
async def test_exec_tools_refuse_until_the_workflow_is_ready(
    engine_db,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    status: str,
    error: str,
    message: str,
) -> None:
    stub_workflow(monkeypatch, status=status, error=error)
    deps = _missing_project_deps(engine_db, tmp_path)

    with pytest.raises(ModelRetry, match=re.escape(message)):
        await exec_tools.run_shell(run_context(deps), "ls")
    assert deps.halt is None


async def test_run_python_executes_in_the_project(deps: TurnDeps) -> None:
    path = _project_path(deps)

    result = await exec_tools.run_python(
        run_context(deps), "open('out.txt', 'w').write('hi')\nprint('done')"
    )

    assert result["exit_code"] == 0
    assert result["stdout"].strip() == "done"
    assert result["timed_out"] is False
    assert (path / "out.txt").read_text() == "hi"
    assert list(path.glob("*.py")) == []


async def test_run_python_passes_the_script_as_stdin_and_leaves_no_stage_file(
    deps: TurnDeps, rec: RecordingExecutor
) -> None:
    """The script goes to the executor as stdin to `python -`, not into the tree."""
    await exec_tools.run_python(run_context(deps), "print(1)")

    [call] = rec.calls
    assert call.stdin == "print(1)"
    assert call.argv == [deps.exec.config.python, "-"]
    assert (call.job, call.timeout) == ("tool", deps.exec.config.timeout)
    assert call.output_cap == deps.exec.config.output_cap
    assert [p for p in _project_path(deps).rglob("*") if ".git" not in p.parts] == []
    assert list(_project_path(deps).rglob(".stage-*")) == []


_SHELL_GUARD_REFUSAL = {
    "error": "Refusing to run a full snakemake workflow in the shell. "
    "Validate with the dry_run tool and dispatch with run_config."
}


@pytest.mark.parametrize(
    ("command", "refused"),
    [
        pytest.param("snakemake -n | head", False, id="dry-run-piped"),
        pytest.param("pixi run snakemake -n", False, id="dry-run-via-pixi"),
        pytest.param("snakemake --lint", False, id="lint"),
        pytest.param("snakemake --dag", False, id="dag"),
        pytest.param("snakemake --unlock", False, id="unlock"),
        pytest.param("snakemake --version", False, id="version"),
        pytest.param("snakemake --help", False, id="help"),
        pytest.param("snakemake --list-rules", False, id="list-rules"),
        pytest.param("snakemake --dry-run", False, id="dry-run-long"),
        pytest.param("snakemake --dryrun", False, id="dryrun-long"),
        pytest.param("ls", False, id="no-snakemake"),
        pytest.param("cat Snakefile", False, id="snakefile-is-not-snakemake"),
        pytest.param(
            "grep snakemake log.txt | head -n 5", False, id="snakemake-as-argument"
        ),
        pytest.param("snakemake -n 2>&1 > log.txt", False, id="dry-run-redirected"),
        pytest.param("snakemake --cores 4", True, id="full-run"),
        pytest.param("pixi run snakemake --cores 4", True, id="full-run-via-pixi"),
        pytest.param("./bin/snakemake --cores 4", True, id="full-run-path-qualified"),
        pytest.param("snakemake -ssnakefile --cores 4", True, id="glued-snakefile"),
        pytest.param("snakemake -n", False, id="dry-run"),
        pytest.param("/usr/bin/snakemake -n", False, id="dry-run-path-qualified"),
        pytest.param("echo snakemake_wrapper", False, id="name-inside-echoed-word"),
        pytest.param("cat my-snakemake-notes.txt", False, id="name-inside-file-name"),
        pytest.param("snakemake -np", False, id="cluster-np"),
        pytest.param("snakemake -pn", False, id="cluster-pn"),
        pytest.param("snakemake --cores 4 -nq", False, id="cluster-nq-after-cores"),
        pytest.param("snakemake -nkfF", False, id="cluster-nkfF"),
        pytest.param("snakemake --dry-run=x", False, id="dry-run-with-value"),
        pytest.param("snakemake --lint=json", False, id="lint-with-value"),
        pytest.param("snakemake --dag=dot", False, id="dag-with-value"),
        pytest.param("snakemake --list-rules=x", False, id="list-with-value"),
        pytest.param("snakemake --cores 4; echo -n", True, id="semicolon-other-n"),
        pytest.param("snakemake --cores 4 | grep -n foo", True, id="pipe-other-n"),
        pytest.param(
            "pixi run snakemake --cores 4 && ls --list-x", True, id="and-other-list"
        ),
        pytest.param(
            "snakemake -n && snakemake --cores 4", True, id="dry-run-then-full-run"
        ),
        pytest.param("snakemake --cores 4 & echo -n", True, id="background-other-n"),
        pytest.param("snakemake --cores 4\necho -n", True, id="newline-other-n"),
        pytest.param("snakemake -sn", True, id="cluster-glued-s"),
        pytest.param("snakemake -cn", True, id="cluster-glued-c"),
        pytest.param("snakemake -jn", True, id="cluster-glued-j"),
        pytest.param("grep snakemake log.txt", False, id="reader-of-snakemake"),
        pytest.param(
            "timeout 600 snakemake --cores 4", True, id="full-run-behind-timeout"
        ),
        pytest.param("echo `snakemake --cores 4`", True, id="backtick-behind-reader"),
        pytest.param("echo $(snakemake --cores 4)", True, id="subshell-behind-reader"),
        pytest.param(
            'echo "$(snakemake --cores 4)"', True, id="quoted-subshell-behind-reader"
        ),
        pytest.param("snakemake > -np", True, id="redirect-operand-is-no-flag"),
        pytest.param("> cat snakemake --cores 4", True, id="redirect-before-command"),
        pytest.param("rg --pre snakemake . input.txt", True, id="rg-preprocessor"),
        pytest.param("rg --pre=snakemake . input.txt", True, id="rg-preprocessor-eq"),
        pytest.param("rg snakemake log.txt", False, id="rg-search"),
        pytest.param("snakemake --cores 4 -- -np", True, id="cluster-after-dashdash"),
        pytest.param("snakemake 2>&1 -n", False, id="fd-redirect-before-flag"),
        # Quoting is outside the plain shape, so even a real dry run goes to dry_run.
        pytest.param("snakemake --config 'label=a;b' -n", True, id="quoted-separator"),
        pytest.param(
            "snakemake --config 'label=a -n b'", True, id="quoted-flag-is-a-value"
        ),
        pytest.param('sh -c "snakemake --cores 4"', True, id="behind-sh-c"),
        pytest.param(
            "echo ok # note\nsnakemake --cores 4", True, id="comment-hides-newline"
        ),
        pytest.param("echo foo#bar; snakemake --cores 4", True, id="hash-in-word"),
        pytest.param("snakemake --cores 4 # -n", True, id="flag-in-comment"),
        pytest.param("grep '#' log.txt", False, id="comment-without-snakemake"),
        pytest.param(
            "echo '>'; snakemake echo --cores 4", True, id="quoted-redirect-operator"
        ),
        pytest.param(
            "> '>>' snakemake cat", True, id="quoted-redirect-filename-before-command"
        ),
        pytest.param(
            "snakemake > '>' -- -np",
            True,
            id="quoted-redirect-before-dashdash",
        ),
        pytest.param(
            "snakemake 2> '<' -- -n", True, id="quoted-fd-redirect-before-dashdash"
        ),
        pytest.param(
            'echo "$(snakemake --cores $(printf 4))"', True, id="nested-substitution"
        ),
        pytest.param(
            "sh -c 'exec snakemake --cores 4' -np", True, id="flag-outside-sh-c"
        ),
        pytest.param("snakemake --cores 4 \\\n-n", True, id="line-continuation"),
        pytest.param(
            "cat log; >x snakemake --cores 4", True, id="separator-then-redirect"
        ),
        pytest.param("snakemake  -n\t--cores 4", False, id="extra-whitespace"),
        pytest.param("snakemake -n > dry.txt 2>&1", False, id="dry-run-to-file"),
        pytest.param("pytest tests/test_snakemake.py", False, id="name-inside-word"),
        pytest.param("timeout 600 snakemake -n", False, id="dry-run-behind-timeout"),
        pytest.param(
            "snakemake -n -- ;snakemake --cores 4", True, id="separator-after-dashdash"
        ),
        pytest.param("snakemake -n -- all", False, id="dry-run-with-target"),
        pytest.param("snakemake;./snakemake -np", True, id="separator-in-executable"),
        pytest.param(
            "x;/usr/bin/snakemake -n", True, id="separator-before-executable-path"
        ),
        pytest.param(
            "pixi run snakemake&&./snakemake -n",
            True,
            id="and-in-executable-behind-pixi",
        ),
    ],
)
def test_shell_guard_judges_snakemake_commands(command: str, *, refused: bool) -> None:
    assert exec_tools._is_foreground_snakemake(command) is refused


@pytest.mark.parametrize(
    "command",
    [
        "snakemake --cores 4",
        "pixi run snakemake -call all",
        "/usr/bin/snakemake -call all",
        "./snakemake all",
    ],
)
async def test_shell_guard_refuses_a_full_run_before_the_executor(
    bare: TurnDeps, command: str
) -> None:
    result = await exec_tools.run_shell(run_context(bare), command)

    assert result == _SHELL_GUARD_REFUSAL
    assert bare.exec.executor.calls == []


async def test_run_shell_hands_a_dry_run_line_to_the_executor(
    deps: TurnDeps, rec: RecordingExecutor
) -> None:
    result = await exec_tools.run_shell(run_context(deps), "snakemake -n | head")

    assert "error" not in result
    [call] = rec.calls
    assert call.argv == ["/bin/sh", "-c", "snakemake -n | head"]
    assert call.cwd == _project_path(deps)


async def test_file_round_trip_and_parent_dirs(deps: TurnDeps) -> None:
    path = _project_path(deps)

    written = await exec_tools.write_file(
        run_context(deps), "sub/dir/note.txt", "hello"
    )

    assert written["bytes_written"] == 5
    assert (path / "sub/dir/note.txt").read_text() == "hello"
    assert await exec_tools.read_file(run_context(deps), "sub/dir/note.txt") == "hello"


async def test_read_file_caps_content(deps: TurnDeps) -> None:
    deps.exec = replace(deps.exec, config=replace(deps.exec.config, output_cap=10))
    await exec_tools.write_file(run_context(deps), "big.txt", "y" * 100)

    content = await exec_tools.read_file(run_context(deps), "big.txt")

    assert content.startswith("y" * 10)
    assert content.endswith("...[truncated]")


async def test_file_tools_refuse_hidden_and_escaping_paths(deps: TurnDeps) -> None:
    root = _project_path(deps)
    (root / ".snakemake" / "log").mkdir(parents=True)
    (root / ".snakemake" / "log" / "run.log").write_text("original")
    (root / ".pypsa-app").mkdir()
    (root / ".pypsa-app" / "project.json").write_text("original")
    (root.parent / "escape.txt").write_text("original")

    accepted = []
    for path in (
        "../escape.txt",
        "/etc/passwd",
        ".git/hooks/x",
        ".pypsa-app/x",
        ".pypsa-app/project.json",
        ".PYPSA-APP/project.json",
        ".snakemake/log/run.log",
        "config/.hidden",
    ):
        for name, args in (
            ("read_file", (path,)),
            ("write_file", (path, "planted")),
            ("edit_file", (path, "original", "planted")),
        ):
            try:
                await getattr(exec_tools, name)(run_context(deps), *args)
            except ModelRetry:
                continue
            accepted.append((name, path))

    assert accepted == []
    assert (root.parent / "escape.txt").read_text() == "original"
    assert (root / ".pypsa-app" / "project.json").read_text() == "original"
    assert (root / ".snakemake" / "log" / "run.log").read_text() == "original"
    for planted in (".git/hooks/x", ".pypsa-app/x", "config/.hidden"):
        assert not (root / planted).exists()


async def test_file_tools_reject_symlink_escape(deps: TurnDeps, tmp_path: Path) -> None:
    path = _project_path(deps)
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    (path / "link.txt").symlink_to(outside)

    with pytest.raises(ModelRetry):
        await exec_tools.read_file(run_context(deps), "link.txt")
    with pytest.raises(ModelRetry):
        await exec_tools.write_file(run_context(deps), "link.txt", "overwritten")
    assert outside.read_text() == "secret"


async def test_write_tools_return_the_workflow_not_ready_guidance(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def not_ready(_deps: TurnDeps) -> dict[str, str]:
        return {"error": "workflow not ready, wait"}

    monkeypatch.setattr(calls, "workflow_not_ready", not_ready)
    monkeypatch.setattr(tree, "folder_present", lambda _project: False)

    with pytest.raises(ModelRetry, match="workflow not ready, wait"):
        await exec_tools.write_file(run_context(deps), "a.txt", "x")


async def test_read_file_on_a_directory_is_a_retry_not_an_error_log(
    deps: TurnDeps, caplog: pytest.LogCaptureFixture
) -> None:
    (_project_path(deps) / "results").mkdir()

    with pytest.raises(ModelRetry, match="not a regular file"):
        await exec_tools.read_file(run_context(deps), "results")

    assert not [r for r in caplog.records if r.levelname == "ERROR"]


async def test_edit_file_on_a_non_utf8_file_is_retryable(deps: TurnDeps) -> None:
    (_project_path(deps) / "data.csv").write_bytes(b"\xff\xfe,1\n")

    with pytest.raises(ModelRetry, match="not UTF-8 text"):
        await exec_tools.edit_file(run_context(deps), "data.csv", "a", "b")


async def test_write_tools_refuse_a_symlink_into_git(deps: TurnDeps) -> None:
    path = _project_path(deps)
    git_config = path / ".git" / "config"
    git_config.write_text("[core]\n")
    (path / "settings.yaml").symlink_to(git_config)
    (path / "cfg").symlink_to(path / ".git")

    for link_path in ("settings.yaml", "cfg/config"):
        with pytest.raises(ModelRetry):
            await exec_tools.write_file(run_context(deps), link_path, "planted")
        with pytest.raises(ModelRetry):
            await exec_tools.edit_file(
                run_context(deps), link_path, "[core]", "planted"
            )
    assert git_config.read_text() == "[core]\n"


async def test_write_tools_replace_a_visible_symlink_not_its_target(
    deps: TurnDeps,
) -> None:
    path = _project_path(deps)
    (path / "real.yaml").write_text("original")
    (path / "alias.yaml").symlink_to(path / "real.yaml")

    await exec_tools.write_file(run_context(deps), "alias.yaml", "new value")

    assert not (path / "alias.yaml").is_symlink()
    assert (path / "alias.yaml").read_text() == "new value"
    assert (path / "real.yaml").read_text() == "original"


async def test_a_viewer_cannot_write(
    engine_db, deps: TurnDeps, project_row: Project
) -> None:
    viewer = add_user(engine_db)
    add_member(engine_db, project_row, viewer, ProjectRole.VIEWER)
    deps.user_id = viewer.id

    with pytest.raises(ModelRetry):
        await exec_tools.write_file(run_context(deps), "a.txt", "x")
    assert not (_project_path(deps) / "a.txt").exists()


@pytest.mark.parametrize("live", [False, True], ids=["idle", "live-run"])
async def test_run_shell_passes_a_read_only_workdir_only_while_a_run_is_live(
    deps: TurnDeps,
    rec: RecordingExecutor,
    monkeypatch: pytest.MonkeyPatch,
    *,
    live: bool,
) -> None:
    if live:
        stub_live_run(monkeypatch, cancellable=True)

    await exec_tools.run_shell(run_context(deps), "ls")

    assert rec.calls[0].policy.workdir_readonly is live


async def test_run_shell_under_local_executor_while_live_reports_the_refusal(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_live_run(monkeypatch, cancellable=True)

    result = await exec_tools.run_shell(run_context(deps), "ls")

    assert "A run is live on this project" in result["error"]


def _tool_calls_free(project: Project) -> bool:
    try:
        with locks.tool_calls_held_off(project.id, wait=0):
            return True
    except locks.ToolCallRunningError:
        return False


@pytest.mark.parametrize("live", [False, True], ids=["idle", "live-run"])
async def test_only_a_writable_call_holds_the_tool_call_lock(
    deps: TurnDeps,
    project_row: Project,
    monkeypatch: pytest.MonkeyPatch,
    *,
    live: bool,
) -> None:
    if live:
        stub_live_run(monkeypatch, cancellable=True)
    free: list[bool] = []
    recorder = RecordingExecutor(
        on_run=lambda: free.append(_tool_calls_free(project_row))
    )
    deps.exec = replace(deps.exec, executor=recorder)

    await exec_tools.run_shell(run_context(deps), "ls")

    assert free == [live]
    assert _tool_calls_free(project_row)


async def test_a_read_only_call_does_not_wait_for_the_tool_call_lock(
    deps: TurnDeps,
    project_row: Project,
    rec: RecordingExecutor,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_live_run(monkeypatch, cancellable=True)

    with locks.tool_calls_held_off(project_row.id, wait=None):
        await asyncio.wait_for(exec_tools.run_shell(run_context(deps), "ls"), 30)

    assert rec.calls[0].policy.workdir_readonly is True


async def test_a_call_queued_across_a_dispatch_is_read_only(
    engine_db, deps: TurnDeps, project_row: Project, rec: RecordingExecutor
) -> None:
    with locks.tool_calls_held_off(project_row.id, wait=None):
        task = asyncio.create_task(exec_tools.run_shell(run_context(deps), "ls"))
        await asyncio.wait([task], timeout=0.5)
        assert not task.done()
        add_live_run(engine_db, project_row)
    await asyncio.wait_for(task, 30)

    assert rec.calls[0].policy.workdir_readonly is True


async def test_a_call_held_off_too_long_is_an_error_result(
    deps: TurnDeps,
    project_row: Project,
    rec: RecordingExecutor,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = time.monotonic
    skipped = 0.0

    def leaping() -> float:
        nonlocal skipped
        skipped += 30
        return clock() + skipped

    with locks.tool_calls_held_off(project_row.id, wait=None):
        monkeypatch.setattr(time, "monotonic", leaping)
        result = await exec_tools.run_shell(run_context(deps), "ls")
        monkeypatch.setattr(time, "monotonic", clock)

    assert "try again" in result["error"]
    assert rec.calls == []


def _fail_the_lock_acquire(
    engine: Engine, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    def fail(*_args: object) -> None:
        raise error

    if engine.dialect.name != "postgresql":
        monkeypatch.setattr(fcntl, "flock", fail)
        return

    def fail_the_lock_query(_conn, _cursor, statement: str, *_args: object) -> None:
        if "pg_try_advisory_lock" in statement:
            fail()

    event.listen(engine, "before_cursor_execute", fail_the_lock_query)


@pytest.mark.parametrize(
    "error",
    [
        OperationalError("SELECT", {}, Exception("server closed the connection")),
        PoolTimeoutError("QueuePool limit reached"),
    ],
    ids=["database-gone", "pool-exhausted"],
)
async def test_a_database_error_taking_the_lock_is_an_error_result(
    engine_db,
    deps: TurnDeps,
    rec: RecordingExecutor,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
) -> None:
    _fail_the_lock_acquire(engine_db.get_bind(), monkeypatch, error)

    result = await exec_tools.run_shell(run_context(deps), "ls")

    assert "internal error" in result["error"]
    assert rec.calls == []


async def test_an_error_of_the_command_is_not_an_error_result(deps: TurnDeps) -> None:
    def broken() -> None:
        msg = "bug"
        raise RuntimeError(msg)

    deps.exec = replace(deps.exec, executor=RecordingExecutor(on_run=broken))

    with pytest.raises(RuntimeError, match="bug"):
        await exec_tools.run_shell(run_context(deps), "ls")


async def test_dry_run_without_a_source_gives_the_model_the_no_source_detail(
    engine_db, deps: TurnDeps, project_row: Project, rec: RecordingExecutor
) -> None:
    project_row.workflow_sha = None
    engine_db.commit()

    result = await exec_tools.dry_run(run_context(deps))

    assert result == {"error": no_source_detail(project_row)}
    assert rec.calls == []
    assert deps.halt is None


async def test_dry_run_while_live_passes_a_read_only_workdir(
    deps: TurnDeps, rec: RecordingExecutor, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_live_run(monkeypatch, cancellable=True)

    await exec_tools.dry_run(run_context(deps))

    assert rec.calls[0].job == "dryrun"
    assert rec.calls[0].policy.workdir_readonly is True


async def test_run_shell_reports_a_live_run_lookup_failure_as_an_error(
    deps: TurnDeps, rec: RecordingExecutor, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch,
        turn_actions,
        "session_live_run",
        raises=UnavailableError("boom"),
    )

    result = await exec_tools.run_shell(run_context(deps), "ls")

    assert "error" in result
    assert rec.calls == []


async def test_a_call_the_exec_host_cannot_run_is_an_error_result(
    deps: TurnDeps,
) -> None:
    ctx = run_context(deps)
    calls_of = {
        "run_python": lambda: exec_tools.run_python(ctx, "print(1)"),
        "run_shell": lambda: exec_tools.run_shell(ctx, "ls"),
        "dry_run": lambda: exec_tools.dry_run(ctx, configfile="config.yaml"),
    }
    for executor, error in (
        (BusyExecutor(), "no VM slot available, try again shortly"),
        (
            RaisingExecutor(RuntimeUnavailableError("exec-host runtime mismatch")),
            "exec-host runtime mismatch",
        ),
        (
            RaisingExecutor(TransportError("exec-host unreachable")),
            "exec-host unreachable",
        ),
    ):
        deps.exec = replace(deps.exec, executor=executor)
        for name, call in calls_of.items():
            assert await call() == {"error": error}, name


async def test_dry_run_reports_an_env_install_failure_and_runs_nothing(
    deps: TurnDeps, rec: RecordingExecutor
) -> None:
    deps.exec = replace(
        deps.exec, envs=FakeEnvs(EnvInstallError("pixi install failed: no space"))
    )

    result = await exec_tools.dry_run(run_context(deps), configfile="config.yaml")

    assert result == {"error": "pixi install failed: no space"}
    assert rec.calls == []


@pytest.mark.parametrize(
    ("kwargs", "tail"),
    [
        pytest.param(
            {"targets": ["all"], "configfile": "config.yaml", "extra_args": ["-p"]},
            ["--configfile", "config.yaml", "-p", "--", "all"],
            id="n-first-then-configfile-extras-targets",
        ),
        pytest.param(
            {"extra_args": ["--forceall", "--cores", "8"]},
            ["--forceall", "--cores", "8"],
            id="n-kept-with-conflicting-args",
        ),
        pytest.param(
            {
                "targets": ["all"],
                "extra_args": [
                    "--set-resources",
                    "a:mem_mb=1",
                    "--set-resources",
                    "b:mem_mb=2",
                    "--",
                    "extra",
                ],
            },
            ["--set-resources", "a:mem_mb=1", "b:mem_mb=2", "--", "extra", "all"],
            id="repeated-sticky-flags-merge",
        ),
    ],
)
async def test_dry_run_builds_argv_with_n_first(
    deps: TurnDeps, rec: RecordingExecutor, kwargs: dict, tail: list[str]
) -> None:
    result = await exec_tools.dry_run(run_context(deps), **kwargs)

    assert rec.calls[0].argv == [*PIXI_PREFIX, "snakemake", "-n", *tail]
    assert result["exit_code"] == 0


async def test_dry_run_names_a_pixi_it_cannot_start(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `env` and `sh` resolve, a bare `pixi` does not.
    monkeypatch.setenv("PATH", "/usr/bin:/bin")

    result = await exec_tools.dry_run(run_context(deps))

    assert result["exit_code"] == -1
    assert result["stderr"].startswith("could not start pixi")


@pytest.mark.parametrize(
    "runs",
    [
        pytest.param({}, id="configured-pixi"),
        pytest.param({"local_enabled": False}, id="local-run-backend-off"),
    ],
)
async def test_local_exec_dry_runs_with_the_configured_pixi(
    deps: TurnDeps, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runs: dict
) -> None:
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    (tmp_path / "bin").mkdir()
    log = tmp_path / "argv.log"
    pixi = write_fake_pixi(tmp_path / "bin", argv_log=log)
    configured = settings_override(
        mode="server",
        runs={"exec_runtime": "unsafe-process", "pixi_path": str(pixi), **runs},
        app={"data_dir": str(tmp_path / "data")},
    )
    workdir = _project_path(deps)
    (workdir / "pixi.lock").write_text("version: 6\n")
    (workdir / "pixi.toml").write_text("[project]\nname = 'x'\n")
    surface = build_local_exec(configured).surface()
    deps.exec = replace(deps.exec, executor=surface.executor, envs=surface.envs)

    result = await exec_tools.dry_run(run_context(deps))

    assert result["exit_code"] == 0, result
    # Only a `run snakemake` call logs the manifest and the workdir it ran in.
    logged = log.read_text().splitlines()
    assert any(line.startswith("MANIFEST=") for line in logged)
    assert f"PWD={workdir}" in logged


@pytest.mark.parametrize(
    ("extra_args", "named"),
    [
        (["--unlock"], ["--unlock"]),
        (["--touch"], ["--touch"]),
        (["-n"], ["--dry-run"]),
        (["--profile", "p"], ["--profile", "compute backend"]),
        (["--configfile", "c.yaml"], ["--configfile", "run request"]),
        (["-e", "slurm"], ["--executor", "compute backend"]),
    ],
)
async def test_dry_run_refuses_listed_flag_before_any_side_effect(
    bare: TurnDeps, extra_args: list[str], named: list[str]
) -> None:
    result = await exec_tools.dry_run(run_context(bare), extra_args=extra_args)

    for fragment in named:
        assert fragment in result["error"]
    assert bare.exec.executor.calls == []


@pytest.mark.parametrize(
    ("extra_args", "flag"),
    [(["--unlock"], "--unlock"), (["--profile", "p"], "--profile")],
)
async def test_run_config_refuses_listed_flag_before_dispatch(
    bare: TurnDeps,
    monkeypatch: pytest.MonkeyPatch,
    extra_args: list[str],
    flag: str,
) -> None:
    dispatch = stub_service(monkeypatch, turn_actions, "start_session_run")

    result = await runs_tools.run_config(
        run_context(bare), configfile="config.yaml", extra_args=extra_args
    )

    assert flag in result["error"]
    assert not dispatch.called


async def test_dry_run_uses_dryrun_timeout_and_job_class(
    deps: TurnDeps, rec: RecordingExecutor
) -> None:
    deps.exec = replace(
        deps.exec, config=replace(deps.exec.config, timeout=42, dryrun_timeout=99)
    )
    rec.pixi = "/opt/pixi/bin/pixi"

    await exec_tools.dry_run(run_context(deps))

    assert rec.calls[0].argv[:2] == ["/opt/pixi/bin/pixi", "run"]
    assert rec.calls[0].timeout == 99
    assert rec.calls[0].job == "dryrun"
    assert rec.calls[0].cwd == _project_path(deps)


async def test_edit_file_replaces_unique_match(deps: TurnDeps) -> None:
    path = _project_path(deps)
    await exec_tools.write_file(run_context(deps), "note.txt", "alpha beta gamma")

    result = await exec_tools.edit_file(run_context(deps), "note.txt", "beta", "delta")

    assert result == {"path": "note.txt", "replacements": 1}
    assert (path / "note.txt").read_text() == "alpha delta gamma"


async def test_edit_file_without_one_match_changes_nothing(deps: TurnDeps) -> None:
    note = _project_path(deps) / "note.txt"
    for content, old, expected in (
        ("alpha beta", "missing", "old_string not found in note.txt"),
        ("beta beta", "beta", "not unique in note.txt (2 matches)"),
        ("abc", "", "not unique"),
        ("aaa", "aa", "not unique"),
    ):
        note.write_text(content)
        try:
            said = await exec_tools.edit_file(run_context(deps), "note.txt", old, "x")
        except ModelRetry as refused:
            said = refused.message
        assert expected in said, (content, old)
        assert note.read_text() == content

    with pytest.raises(ModelRetry, match=r"absent\.txt"):
        await exec_tools.edit_file(run_context(deps), "absent.txt", "a", "b")


async def test_edit_file_empty_old_string_writes_an_empty_file(deps: TurnDeps) -> None:
    await exec_tools.write_file(run_context(deps), "note.txt", "")

    await exec_tools.edit_file(run_context(deps), "note.txt", "", "first")

    assert (_project_path(deps) / "note.txt").read_text() == "first"


async def test_read_file_refuses_a_symlink_planted_at_the_resolved_path(
    deps: TurnDeps, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A symlink swapped in after the path check is refused by the open itself."""
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    root = _project_path(deps)
    (root / "data.txt").symlink_to(outside)
    # the path check saw a regular file here
    monkeypatch.setattr(tree, "resolve_visible", lambda _project, p, **_: root / p)

    with pytest.raises(ModelRetry, match="Could not read"):
        await exec_tools.read_file(run_context(deps), "data.txt")


@pytest.mark.parametrize("tool", ["write_file", "edit_file"])
async def test_file_writes_refuse_while_a_run_is_live(
    engine_db, deps: TurnDeps, project_row: Project, tool: str
) -> None:
    run = add_live_run(engine_db, project_row, RunStatus.RUNNING)
    (_project_path(deps) / "a.txt").write_text("old")

    if tool == "write_file":
        result = await exec_tools.write_file(run_context(deps), "a.txt", "new")
    else:
        result = await exec_tools.edit_file(run_context(deps), "a.txt", "old", "new")

    assert str(run.id) in result["error"]
    assert f"cancel_run({run.id})" in result["error"]
    assert (_project_path(deps) / "a.txt").read_text() == "old"


@pytest.fixture
def lazy_project(
    engine_db, project_row: Project, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Project]:
    """A project whose large published file is a dangling tier link."""
    for _ in hub_bucket(monkeypatch):
        settings_override(mode="server", store={"lazy_min_bytes": 100})
        put_file(project_row, "out/big.nc", LAZY)
        hub.request_publish(engine_db, project_row.id, cause="write")
        engine_db.commit()
        assert hub.publish_project(project_row.id).version is not None
        shutil.rmtree(project_dir(project_row))
        hub.ensure_current(project_row.id)
        assert not (project_dir(project_row) / "out/big.nc").exists()
        yield project_row


async def test_read_file_fetches_a_lazy_link(
    deps: TurnDeps, lazy_project: Project
) -> None:
    result = await exec_tools.read_file(run_context(deps), "out/big.nc")

    assert result == LAZY.decode()
    assert (_project_path(deps) / "out/big.nc").read_bytes() == LAZY


async def test_fetch_files_reports_a_lazy_link_present_with_its_size(
    deps: TurnDeps, lazy_project: Project
) -> None:
    result = await exec_tools.fetch_files(run_context(deps), ["out"])

    assert "out: present, 1 files, 500 bytes" in result
    assert (_project_path(deps) / "out/big.nc").read_bytes() == LAZY


async def test_fetch_files_repeated_directory_matches_the_deduped_request(
    deps: TurnDeps, engine_db, project_row: Project
) -> None:
    put_file(project_row, "out/a.nc", b"aaaa")
    put_file(project_row, "out/b.nc", b"bb")

    once = await exec_tools.fetch_files(run_context(deps), ["out"])
    many = await exec_tools.fetch_files(run_context(deps), ["out"] * 50)

    assert many.splitlines() == once.splitlines() * 50


async def test_fetch_files_refuses_more_than_the_path_cap(
    deps: TurnDeps, engine_db, project_row: Project
) -> None:
    paths = [f"out/{i}.nc" for i in range(agent_files.MAX_FETCH_PATHS + 1)]

    with pytest.raises(ModelRetry, match=str(agent_files.MAX_FETCH_PATHS)):
        await exec_tools.fetch_files(run_context(deps), paths)


async def test_fetch_files_aggregation_leaves_the_event_loop_free(
    deps: TurnDeps, engine_db, project_row: Project, monkeypatch
) -> None:
    put_file(project_row, "out/a.nc", b"aaaa")
    real = asyncio.to_thread
    offloaded = []

    async def recording(func, /, *args, **kwargs):
        offloaded.append(func)
        return await real(func, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", recording)
    await exec_tools.fetch_files(run_context(deps), ["out"])

    assert agent_files._aggregate_paths in offloaded


def _vm_result(seconds: float = 10.0, cpus: int = 2) -> ExecResult:
    return ExecResult(
        stdout="",
        stderr="",
        exit_code=0,
        truncated=False,
        timed_out=False,
        vm_seconds=seconds,
        vm_cpus=cpus,
    )


def _exec_rows(db) -> list[LedgerEntry]:
    db.expire_all()
    return list(db.scalars(select(LedgerEntry)))


def _context(deps: TurnDeps) -> UsageContext:
    return UsageContext(deps.user_id, deps.project_id, None)


@pytest.mark.parametrize(
    ("rate", "price", "amount"),
    [
        pytest.param(3.6, 1000, -20000, id="priced"),
        pytest.param(0.0, 0, 0, id="default-rate"),
    ],
)
async def test_a_tool_call_in_a_usage_context_writes_one_exec_row(
    deps: TurnDeps, engine_db, rate: float, price: int, amount: int
) -> None:
    settings_override(billing={"exec_cpu_hour_rate": rate})
    deps.exec = replace(deps.exec, executor=RecordingExecutor(result=_vm_result()))

    with usage_context(_context(deps)):
        await exec_tools.run_python(run_context(deps), "print(1)")

    (row,) = _exec_rows(engine_db)
    assert (row.meter, row.resource, row.unit) == (Meter.EXEC, "tool", "core_second")
    assert row.quantity == 20
    assert row.unit_price == price
    assert row.amount == amount
    assert row.source_kind == "exec_call"
    assert row.user_id == deps.user_id
    assert not (row.detail or {}).get("estimated")


async def test_a_dry_run_writes_a_dryrun_row(deps: TurnDeps, engine_db) -> None:
    settings_override(billing={"exec_cpu_hour_rate": 3.6})
    deps.exec = replace(deps.exec, executor=RecordingExecutor(result=_vm_result()))

    with usage_context(_context(deps)):
        await exec_tools.dry_run_impl(deps)

    (row,) = _exec_rows(engine_db)
    assert (row.meter, row.resource) == (Meter.EXEC, "dryrun")


async def test_a_call_without_vm_seconds_or_context_writes_no_row(
    deps: TurnDeps, engine_db
) -> None:
    settings_override(billing={"exec_cpu_hour_rate": 3.6})

    with usage_context(_context(deps)):
        await exec_tools.run_python(run_context(deps), "print(1)")
    deps.exec = replace(deps.exec, executor=RecordingExecutor(result=_vm_result()))
    await exec_tools.run_python(run_context(deps), "print(1)")

    assert _exec_rows(engine_db) == []


@pytest.fixture
def pass_2_5_seconds(monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    """Freeze the clock and return what moves it, with a price of 1000 set."""
    settings_override(billing={"exec_cpu_hour_rate": 3.6})
    now = [100.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    return lambda: now.append(now.pop() + 2.5)


async def _cancel_in_flight(
    deps: TurnDeps, call, pass_time: Callable[[], None]
) -> None:
    """Start `call` against a VM that never answers, and cancel it."""
    started = asyncio.Event()
    deps.exec = replace(
        deps.exec,
        executor=RecordingExecutor(delay=60, on_run=started.set, vm_cpus=4),
    )
    with usage_context(_context(deps)):
        task = asyncio.create_task(call())
        await started.wait()
        pass_time()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


def _assert_estimated(engine_db, caplog, resource: str) -> None:
    (row,) = _exec_rows(engine_db)
    assert (row.meter, row.resource, row.unit) == (Meter.EXEC, resource, "core_second")
    # 2.5 s on 4 CPUs.
    assert (row.quantity, row.amount) == (10, -10000)
    assert row.detail == {"estimated": True}
    warnings = [r for r in caplog.records if "estimated" in r.getMessage()]
    assert [r.levelname for r in warnings] == ["WARNING"]


@pytest.mark.parametrize(
    ("resource", "call"),
    [
        pytest.param(
            "tool",
            lambda deps: exec_tools.run_python(run_context(deps), "print(1)"),
            id="tool",
        ),
        pytest.param("dryrun", exec_tools.dry_run_impl, id="dryrun"),
    ],
)
async def test_a_cancelled_call_writes_an_estimated_row(
    deps: TurnDeps, engine_db, caplog, pass_2_5_seconds, resource: str, call
) -> None:
    await _cancel_in_flight(deps, lambda: call(deps), pass_2_5_seconds)

    _assert_estimated(engine_db, caplog, resource)


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(EnvInstallError("boom"), id="executor"),
        pytest.param(TransportError("boom"), id="transport"),
        pytest.param(RuntimeUnavailableError("boom"), id="unavailable"),
        pytest.param(ValueError("boom"), id="unexpected"),
    ],
)
async def test_a_failed_call_writes_an_estimated_row(
    deps: TurnDeps, engine_db, caplog, pass_2_5_seconds, error: Exception
) -> None:
    executor = RaisingExecutor(error, vm_cpus=4, on_run=pass_2_5_seconds)
    deps.exec = replace(deps.exec, executor=executor)

    with usage_context(_context(deps)):
        if isinstance(error, ValueError):
            with pytest.raises(ValueError, match="boom"):
                await exec_tools.run_python(run_context(deps), "print(1)")
        else:
            result = await exec_tools.run_python(run_context(deps), "print(1)")
            assert "error" in result

    _assert_estimated(engine_db, caplog, "tool")


async def test_the_wait_for_a_lost_calls_end_is_not_charged(
    deps: TurnDeps,
    engine_db,
    caplog,
    pass_2_5_seconds,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        pass_2_5_seconds()
        if request.url.path == "/calls/stream":
            raise httpx.ReadError("lost", request=request)
        return httpx.Response(204)

    client = ExecHostClient("http://x", "s", transport=httpx.MockTransport(handle))
    monkeypatch.setattr(client, "vm_cpus", lambda _job: 4)
    deps.exec = replace(deps.exec, executor=client)

    with usage_context(_context(deps)):
        await exec_tools.run_python(run_context(deps), "print(1)")
    await client.stop()

    _assert_estimated(engine_db, caplog, "tool")


async def test_a_second_cancel_does_not_drop_the_row(deps: TurnDeps, engine_db) -> None:
    loop = asyncio.get_running_loop()
    loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
    started, release = asyncio.Event(), threading.Event()
    recording = asyncio.Event()

    class SignalsRecording(RecordingExecutor):
        # Read last before the row is written, so the waiter resumes during the write.
        def vm_cpus(self, job) -> int:
            recording.set()
            return super().vm_cpus(job)

    def occupy_the_only_thread() -> None:
        loop.run_in_executor(None, release.wait)
        started.set()

    deps.exec = replace(
        deps.exec,
        executor=SignalsRecording(delay=60, on_run=occupy_the_only_thread, vm_cpus=4),
    )
    with usage_context(_context(deps)):
        task = asyncio.create_task(exec_tools.run_python(run_context(deps), "print(1)"))
        await started.wait()
        task.cancel()
        await recording.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    release.set()

    # One thread works in order, so this returns after the queued write.
    await loop.run_in_executor(None, lambda: None)

    assert len(_exec_rows(engine_db)) == 1


async def test_a_failed_call_without_a_vm_writes_no_row(
    deps: TurnDeps, engine_db, caplog
) -> None:
    deps.exec = replace(deps.exec, executor=RaisingExecutor(TransportError("boom")))

    with usage_context(_context(deps)):
        await exec_tools.run_python(run_context(deps), "print(1)")

    assert _exec_rows(engine_db) == []
    assert not [r for r in caplog.records if "meter" in r.name]


@pytest.mark.parametrize(
    "error",
    [HostUnreachableError("not sent"), ExecBudgetError("not sent")],
    ids=["unreachable", "budget"],
)
async def test_a_call_that_never_reached_the_host_writes_no_row(
    deps: TurnDeps, engine_db, caplog, error: Exception
) -> None:
    deps.exec = replace(deps.exec, executor=RaisingExecutor(error, vm_cpus=4))

    with usage_context(_context(deps)):
        result = await exec_tools.run_python(run_context(deps), "print(1)")

    assert result == {"error": "not sent"}
    assert _exec_rows(engine_db) == []
    assert not [r for r in caplog.records if "meter" in r.name]


async def test_a_call_of_a_deleted_project_charges_the_user(
    deps: TurnDeps, engine_db
) -> None:
    def delete_project() -> None:
        engine_db.delete(engine_db.get(Project, deps.project_id))
        engine_db.commit()

    deps.exec = replace(
        deps.exec,
        executor=RecordingExecutor(result=_vm_result(), on_run=delete_project),
    )

    with usage_context(_context(deps)):
        await exec_tools.run_python(run_context(deps), "print(1)")

    (row,) = _exec_rows(engine_db)
    assert (row.user_id, row.project_id, row.quantity) == (deps.user_id, None, 20)


# --- copy_analysis_code ---------------------------------------------------------

EXTRACT = "python analysis/extract_quantities.py --files <solved files or a glob>"
PROGRAM = (
    "python analysis/flat_program.py --quantities analysis/quantities "
    "--inputs analysis/inputs.json --out analysis/results"
)


def _with_program(deps: TurnDeps, tmp_path: Path, model: str | None = "alpha") -> Path:
    """Bind `deps` to a copy of the fixture tree whose method flat has a program."""
    root = tmp_path / "registry"
    shutil.copytree(FIXTURE_TREE, root)
    add_method_script(root)
    deps.knowledge = Registry.open(root).knowledge(model)
    return root


def _extraction(deps: TurnDeps, *ids: str) -> str:
    handle = deps.knowledge
    assert handle is not None
    return extraction_script(
        handle.driver(),
        [r for r in handle.recipes() if r.id in ids],
        [q for q in handle.quantities() if q.id in ids],
    )


async def test_a_method_program_is_copied_unchanged_with_its_extraction(
    deps: TurnDeps, tmp_path: Path
) -> None:
    _with_program(deps, tmp_path)

    copied = await exec_tools.copy_analysis_code(run_context(deps), "flat")

    analysis = _project_path(deps) / "analysis"
    assert (analysis / "flat_program.py").read_text() == METHOD_SCRIPT
    extraction = (analysis / "extract_quantities.py").read_text()
    assert extraction == _extraction(deps, "system-cost")
    assert copied == {
        "written": [
            {
                "path": "analysis/extract_quantities.py",
                "bytes_written": len(extraction.encode()),
            },
            {
                "path": "analysis/flat_program.py",
                "bytes_written": len(METHOD_SCRIPT.encode()),
            },
        ],
        "commands": [f"{EXTRACT} --quantities system-cost", PROGRAM],
        "recipes": [
            {
                "id": "system-cost",
                "how": "capital cost times capacity",
                "caveats": ["Fixture only."],
            }
        ],
        "inputs_file": "analysis/inputs.json",
        "inputs": {
            "site_heat": "site.heat_mw: the heat the site needs, MW.",
            "hp_cop": "tech.hp_cop: heat out per electricity in.",
            "loan": "fin.loan_share: the share of the cost a loan pays.",
            "support": "support.kind: the support scheme that applies.",
        },
    }


async def test_named_quantities_alone_copy_only_the_extraction(
    deps: TurnDeps, tmp_path: Path
) -> None:
    _with_program(deps, tmp_path)

    copied = await exec_tools.copy_analysis_code(
        run_context(deps), quantity_ids=["system-cost"]
    )

    assert [w["path"] for w in copied["written"]] == ["analysis/extract_quantities.py"]
    assert copied["commands"] == [f"{EXTRACT} --quantities system-cost"]
    assert not (_project_path(deps) / "analysis" / "flat_program.py").exists()


def _add_wind_share(root: Path, requires: str) -> None:
    path = root / "models" / "alpha" / "quantities.yaml"
    path.write_text(
        path.read_text()
        + f"""- id: wind-share
  how: wind output over all output
  requires: [{requires}]
  code: |
    def wind_share(ds, args):
        return [{{"value": 0.5}}]
"""
    )


async def test_a_recipe_brings_the_recipes_it_requires(
    deps: TurnDeps, tmp_path: Path
) -> None:
    _add_wind_share(_with_program(deps, tmp_path), "system-cost")

    copied = await exec_tools.copy_analysis_code(
        run_context(deps), quantity_ids=["wind-share"]
    )

    extraction = (_project_path(deps) / "analysis/extract_quantities.py").read_text()
    assert extraction == _extraction(deps, "system-cost", "wind-share")
    assert copied["commands"] == [f"{EXTRACT} --quantities system-cost,wind-share"]


async def test_a_recipe_that_requires_one_without_a_recipe_is_named(
    bare: TurnDeps, tmp_path: Path
) -> None:
    _add_wind_share(_with_program(bare, tmp_path), "optimal-capacity")

    with pytest.raises(ModelRetry, match="requires optimal-capacity, which has none"):
        await exec_tools.copy_analysis_code(
            run_context(bare), quantity_ids=["wind-share"]
        )


async def test_without_a_model_the_program_is_copied_and_the_gap_named(
    deps: TurnDeps, tmp_path: Path
) -> None:
    _with_program(deps, tmp_path, model=None)

    copied = await exec_tools.copy_analysis_code(run_context(deps), "flat")

    assert [w["path"] for w in copied["written"]] == ["analysis/flat_program.py"]
    assert copied["commands"] == [PROGRAM]
    assert copied["no_recipe"] == ["system-cost"]
    assert copied["note"] == (
        "No model is bound, so there is no recipe for system-cost; the program "
        "needs these tables under analysis/quantities."
    )


@pytest.mark.parametrize(
    ("method_id", "quantity_ids", "match"),
    [
        (None, None, "Name a method, quantities or both"),
        ("dir", None, "The method dir has no program"),
        ("nope", None, "No method 'nope'"),
        (None, ["nope"], "No quantity 'nope'"),
        (None, ["wind-share"], "alpha has no recipe for wind-share"),
    ],
)
async def test_what_cannot_be_copied_is_a_retry_and_writes_nothing(
    bare: TurnDeps,
    tmp_path: Path,
    method_id: str | None,
    quantity_ids: list[str] | None,
    match: str,
) -> None:
    _with_program(bare, tmp_path)

    with pytest.raises(ModelRetry, match=match):
        await exec_tools.copy_analysis_code(run_context(bare), method_id, quantity_ids)

    assert not (_project_path(bare) / "analysis").exists()


async def test_copying_refuses_without_a_knowledge_base(bare: TurnDeps) -> None:
    bare.knowledge = None

    with pytest.raises(ModelRetry, match="no knowledge base"):
        await exec_tools.copy_analysis_code(run_context(bare), "flat")


async def test_copying_refuses_while_a_run_is_live(
    engine_db, deps: TurnDeps, project_row: Project, tmp_path: Path
) -> None:
    _with_program(deps, tmp_path)
    run = add_live_run(engine_db, project_row, RunStatus.RUNNING)

    copied = await exec_tools.copy_analysis_code(run_context(deps), "flat")

    assert f"cancel_run({run.id})" in copied["error"]
    assert copied["written"] == []
    assert not (_project_path(deps) / "analysis").exists()


async def test_dry_run_fills_an_unfilled_project(
    unfilled_deps: TurnDeps, unfilled_env
) -> None:
    db, _user, project = unfilled_env
    recorder = RecordingExecutor()
    unfilled_deps.exec = replace(unfilled_deps.exec, executor=recorder)

    await exec_tools.dry_run(run_context(unfilled_deps))

    assert source_state(db, project) == "filled"
    assert (project_dir(project) / "Snakefile").exists()
    assert recorder.calls[0].job == "dryrun"


async def test_a_dry_run_by_a_former_editor_leaves_the_project_unfilled(
    unfilled_deps: TurnDeps, unfilled_env
) -> None:
    db, _user, project = unfilled_env
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    unfilled_deps.user_id = viewer.id

    refused = await exec_tools.dry_run(run_context(unfilled_deps))

    assert "error" in refused
    assert source_state(db, project) == "unfilled"


async def test_edit_file_of_a_template_path_fills_and_applies_the_edit(
    unfilled_deps: TurnDeps, unfilled_env
) -> None:
    db, _user, project = unfilled_env
    snakefile = project_dir(project) / "Snakefile"

    result = await exec_tools.edit_file(
        run_context(unfilled_deps), "Snakefile", "rule", "# edited\nrule"
    )

    assert result == {"path": "Snakefile", "replacements": 1}
    assert source_state(db, project) == "filled"
    assert snakefile.read_text().startswith("# edited\nrule")


async def test_a_failing_fill_in_a_dry_run_is_a_retry_for_the_model(
    unfilled_deps: TurnDeps, unfilled_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _user, project = unfilled_env

    with (
        downloads_fail(monkeypatch),
        pytest.raises(ModelRetry, match="workflow source could not be prepared"),
    ):
        await exec_tools.dry_run(run_context(unfilled_deps))

    assert source_state(db, project) == "unfilled"


async def test_a_failing_fill_in_a_write_is_a_retry_for_the_model(
    unfilled_deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    with (
        downloads_fail(monkeypatch),
        pytest.raises(ModelRetry, match="workflow source could not be prepared"),
    ):
        await exec_tools.write_file(run_context(unfilled_deps), "notes.txt", "x")


async def test_shell_and_python_leave_a_project_unfilled(
    unfilled_deps: TurnDeps, unfilled_env
) -> None:
    db, _user, project = unfilled_env
    unfilled_deps.exec = replace(unfilled_deps.exec, executor=RecordingExecutor())
    unfilled_deps.knowledge = fixture_knowledge("alpha")

    await exec_tools.run_shell(run_context(unfilled_deps), "ls")
    await exec_tools.run_python(run_context(unfilled_deps), "print(1)")
    await knowledge_tools.list_topics(run_context(unfilled_deps))

    assert source_state(db, project) == "unfilled"
    assert not (project_dir(project) / "Snakefile").exists()
