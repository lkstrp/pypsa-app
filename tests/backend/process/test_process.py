"""The backend's one subprocess boundary, contracted against real tiny
processes: `sh -c` for generic commands, real `git` for the git wrapper.
Nothing here is faked — a passing suite is a passing subprocess policy.
"""

from __future__ import annotations

import os
import signal
import sys
import time
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import (
    OutputLimitError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.process.command import (
    WatchedResult,
    physical_memory,
    run_command,
    run_git,
    run_watched,
)
from tests.support.git import git
from tests.support.memory import peak_traced
from tests.support.procs import wait_dead

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


# --- run_command -------------------------------------------------------


def test_run_command_returns_output_for_a_passing_command(tmp_path: Path) -> None:
    result = run_command(
        ["sh", "-c", "echo out; echo err >&2"], cwd=tmp_path, timeout=5
    )

    assert result.stdout == "out\n"
    assert result.stderr == "err\n"
    assert result.returncode == 0
    assert result.ok is True


def test_run_command_returns_output_for_a_failing_command_with_check_false(
    tmp_path: Path,
) -> None:
    result = run_command(
        ["sh", "-c", "echo err >&2; exit 3"], cwd=tmp_path, timeout=5, check=False
    )

    assert result.stderr == "err\n"
    assert result.returncode == 3
    assert result.ok is False


def test_exact_output_round_trips_every_byte(tmp_path: Path) -> None:
    result = run_command(["printf", r"a\rb\377"], cwd=tmp_path, timeout=5, exact=True)

    assert os.fsencode(result.stdout) == b"a\rb\xff"


def test_output_goes_to_the_given_file(tmp_path: Path) -> None:
    with (tmp_path / "out").open("wb") as file:
        result = run_command(["printf", "out"], cwd=tmp_path, timeout=5, stdout=file)

    assert (tmp_path / "out").read_bytes() == b"out"
    assert result.stdout == ""


def test_check_true_on_nonzero_raises_unprocessable_with_stripped_stderr(
    tmp_path: Path,
) -> None:
    with pytest.raises(UnprocessableError) as excinfo:
        run_command(["sh", "-c", "echo boom >&2; exit 1"], cwd=tmp_path, timeout=5)

    assert excinfo.value.detail == "boom"


def test_missing_binary_raises_unprocessable_with_check_true(tmp_path: Path) -> None:
    with pytest.raises(UnprocessableError):
        run_command(["no-such-binary-xyz"], cwd=tmp_path, timeout=5)


def test_missing_binary_returns_127_with_check_false(tmp_path: Path) -> None:
    result = run_command(["no-such-binary-xyz"], cwd=tmp_path, timeout=5, check=False)

    assert result.returncode == 127
    assert result.stdout == ""
    assert result.stderr != ""


def test_timeout_raises_unavailable_and_kills_the_child(
    tmp_path: Path,
) -> None:
    pidfile = tmp_path / "pid"
    argv = ["sh", "-c", f"echo $$ > {pidfile}; sleep 5"]

    with pytest.raises(UnavailableError):
        run_command(argv, cwd=tmp_path, timeout=0.3)

    pid = int(pidfile.read_text().strip())
    wait_dead(pid)


def test_output_at_the_limit_returns(tmp_path: Path) -> None:
    result = run_command(["printf", "12345"], cwd=tmp_path, timeout=5, max_output=5)

    assert result.stdout == "12345"


@pytest.mark.parametrize("check", [True, False])
def test_output_past_the_limit_raises(tmp_path: Path, *, check: bool) -> None:
    with pytest.raises(OutputLimitError, match="sh printed more than 5 bytes"):
        run_command(
            ["sh", "-c", "printf 123456"],
            cwd=tmp_path,
            timeout=5,
            check=check,
            max_output=5,
        )


def test_endless_output_is_not_held_in_memory(tmp_path: Path) -> None:
    argv = ["head", "-c", str(100 * 1024**2), "/dev/zero"]

    with peak_traced() as peak, pytest.raises(OutputLimitError):
        run_command(argv, cwd=tmp_path, timeout=30, max_output=8 * 1024**2)

    assert peak.bytes < 32 * 1024**2


def test_much_stderr_does_not_block_and_keeps_its_end(tmp_path: Path) -> None:
    code = (
        "import sys; sys.stderr.write('x' * (10 * 1024**2) + 'the end'); print('done')"
    )

    with peak_traced() as peak:
        result = run_command([sys.executable, "-c", code], cwd=tmp_path, timeout=30)

    assert result.stdout == "done\n"
    assert result.stderr == "x" * (64 * 1024 - 7) + "the end"
    assert peak.bytes < 8 * 1024**2


def test_captured_text_has_universal_newlines(tmp_path: Path) -> None:
    result = run_command(
        ["sh", "-c", r"printf 'a\r\nb\rc\377'; printf 'd\r\n' >&2"],
        cwd=tmp_path,
        timeout=5,
    )

    assert result.stdout == "a\nb\nc\ufffd"
    assert result.stderr == "d\n"


def test_captured_text_is_utf8_in_utf8_mode(tmp_path: Path) -> None:
    code = (
        "from pathlib import Path; "
        "from pypsa_app.backend.process.command import run_command; "
        r"out = run_command(['printf', r'\303\274'], cwd=Path('.'), timeout=5); "
        "print(ascii(out.stdout))"
    )

    result = run_command(
        [sys.executable, "-X", "utf8", "-c", code],
        cwd=tmp_path,
        timeout=60,
        env={"LC_ALL": "C"},
    )

    assert result.stdout.strip() == r"'\xfc'"


def test_timeout_kills_a_grandchild_that_holds_the_pipe(tmp_path: Path) -> None:
    pidfile = tmp_path / "pid"
    argv = ["sh", "-c", f"sleep 30 & echo $! > {pidfile}"]

    with pytest.raises(UnavailableError):
        run_command(argv, cwd=tmp_path, timeout=0.5)

    wait_dead(int(pidfile.read_text()), timeout=2)


def test_the_limit_kills_the_whole_group(tmp_path: Path) -> None:
    pidfile = tmp_path / "pid"
    argv = ["sh", "-c", f"sleep 30 & echo $! > {pidfile}; printf 123456; wait"]

    with pytest.raises(OutputLimitError):
        run_command(argv, cwd=tmp_path, timeout=10, max_output=5)

    wait_dead(int(pidfile.read_text()), timeout=2)


def test_env_overrides_are_layered_over_the_inherited_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PYPSA_APP_TEST_INHERITED", "from-parent")

    result = run_command(
        ["sh", "-c", "echo $PYPSA_APP_TEST_INHERITED $PYPSA_APP_TEST_OVERRIDE"],
        cwd=tmp_path,
        timeout=5,
        env={"PYPSA_APP_TEST_OVERRIDE": "from-override"},
    )

    assert result.stdout == "from-parent from-override\n"


# --- run_watched -------------------------------------------------------


def watched(
    code: str,
    cwd: Path,
    *,
    timeout: float = 30,
    memory_limit: int = 2**32,
    stdin: bytes = b"",
) -> WatchedResult:
    return run_watched(
        [sys.executable, "-c", code],
        cwd=cwd,
        timeout=timeout,
        memory_limit=memory_limit,
        inherit={"PATH", "PYPSA_APP_TEST_KEPT"},
        stdin=stdin,
    )


def test_run_watched_returns_exit_code_and_stderr(tmp_path: Path) -> None:
    result = watched("import sys; sys.stderr.write('boom'); sys.exit(3)", tmp_path)

    assert (result.returncode, result.stderr, result.stopped) == (3, "boom", None)


def test_run_watched_keeps_only_the_end_of_stderr(tmp_path: Path) -> None:
    code = "import sys; sys.stderr.write('a' * 10000 + 'b' * 8192)"

    assert watched(code, tmp_path).stderr == "b" * 8192


def test_run_watched_passes_only_inherited_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PYPSA_APP_TEST_KEPT", "kept")
    monkeypatch.setenv("DATABASE_URL", "postgresql://secret")
    code = (
        "import os, sys; sys.stderr.write("
        "f\"{os.getenv('PYPSA_APP_TEST_KEPT')} {os.getenv('DATABASE_URL')}\")"
    )

    assert watched(code, tmp_path).stderr == "kept None"


def test_run_watched_raises_unavailable_for_a_missing_command(tmp_path: Path) -> None:
    with pytest.raises(UnavailableError) as excinfo:
        run_watched(
            [str(tmp_path / "pypsa-app-no-such-command")],
            cwd=tmp_path,
            timeout=5,
            memory_limit=2**32,
            inherit=(),
            stdin=b"",
        )
    # The detail reaches clients, which see no path.
    assert excinfo.value.detail == "the program could not be started"


def test_run_watched_stops_a_child_above_the_memory_limit(tmp_path: Path) -> None:
    # Written bytes, not zeroed pages, so that they are resident.
    code = "import time; data = b'x' * (300 << 20); time.sleep(30)"

    result = watched(code, tmp_path, memory_limit=150 << 20)

    assert result.stopped == "memory"
    assert result.returncode == -signal.SIGKILL
    assert result.peak_rss > 150 << 20


def test_run_watched_stops_a_child_past_the_timeout(tmp_path: Path) -> None:
    result = watched("import time; time.sleep(30)", tmp_path, timeout=0.5)

    assert result.stopped == "timeout"
    assert result.returncode == -signal.SIGKILL


def test_run_watched_starts_the_child_in_its_own_session(tmp_path: Path) -> None:
    code = "import os, sys; sys.exit(os.getsid(0) != os.getpid())"

    assert watched(code, tmp_path).returncode == 0


def test_run_watched_keeps_stdin_open_while_the_child_runs(tmp_path: Path) -> None:
    code = (
        "import select, sys; data = sys.stdin.buffer.raw.read(5); "
        "ended = bool(select.select([sys.stdin], [], [], 0.5)[0]); "
        "sys.stderr.write(f'{data!r} {ended}')"
    )

    assert watched(code, tmp_path, stdin=b"input").stderr == "b'input' False"


def test_run_watched_delivers_input_larger_than_a_pipe(tmp_path: Path) -> None:
    code = "import sys; sys.stderr.write(str(len(sys.stdin.buffer.read(1 << 20))))"

    assert watched(code, tmp_path, stdin=b"x" * (1 << 20)).stderr == str(1 << 20)


def test_run_watched_times_out_a_child_that_never_reads(tmp_path: Path) -> None:
    result = watched(
        "import time; time.sleep(30)", tmp_path, timeout=0.5, stdin=b"x" * (1 << 20)
    )

    assert result.stopped == "timeout"


def test_run_watched_ignores_a_child_that_ends_without_reading(tmp_path: Path) -> None:
    result = watched(
        "import os, time; os.close(0); time.sleep(0.5)",
        tmp_path,
        stdin=b"x" * (1 << 20),
    )

    assert result.returncode == 0


def test_run_watched_does_not_block_on_much_output(tmp_path: Path) -> None:
    code = "import sys; [s.write('x' * (2 << 20)) for s in (sys.stdout, sys.stderr)]"

    result = watched(code, tmp_path)

    assert (result.returncode, result.stopped) == (0, None)


class _Interrupted(BaseException):
    pass


@pytest.mark.parametrize(
    "run",
    [
        pytest.param(
            lambda code, cwd: run_command(
                [sys.executable, "-c", code], cwd=cwd, timeout=20
            ),
            id="run_command",
        ),
        pytest.param(watched, id="run_watched"),
    ],
)
def test_an_interrupt_leaves_no_child(
    tmp_path: Path, run: Callable[[str, Path], object]
) -> None:
    def interrupt(*_: object) -> None:
        raise _Interrupted

    code = (
        "import os, signal, time; open('pid', 'w').write(str(os.getpid())); "
        "time.sleep(0.2); os.kill(os.getppid(), signal.SIGUSR1); time.sleep(30)"
    )
    previous = signal.signal(signal.SIGUSR1, interrupt)
    try:
        with pytest.raises(_Interrupted):
            run(code, tmp_path)
    finally:
        signal.signal(signal.SIGUSR1, previous)

    wait_dead(int((tmp_path / "pid").read_text()), timeout=2)


def test_physical_memory_is_the_memory_of_the_machine() -> None:
    pages = os.sysconf("SC_PHYS_PAGES")

    assert physical_memory() == pages * os.sysconf("SC_PAGE_SIZE")


# --- run_git -------------------------------------------------------------


def test_run_git_does_not_pass_on_server_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://secret")
    printenv = [
        "-c",
        "alias.printvars=!echo [$DATABASE_URL] [$HOME] [$CALLER]",
        "printvars",
    ]

    result = run_git(printenv, cwd=tmp_path, env={"CALLER": "kept"})

    assert result.stdout == f"[] [{os.environ['HOME']}] [kept]\n"


def test_run_git_commits_with_the_fixed_identity(tmp_path: Path) -> None:
    git("init", "-b", "main", cwd=tmp_path)
    (tmp_path / "f.txt").write_text("x")
    run_git(["add", "f.txt"], cwd=tmp_path)

    run_git(["commit", "-m", "init"], cwd=tmp_path)

    email = run_git(["log", "-1", "--format=%ae"], cwd=tmp_path).stdout.strip()
    assert email == "pypsa-app@localhost"


def test_run_git_disables_credential_helpers(tmp_path: Path) -> None:
    """A 401 from a remote must fail at once with git's own message, never
    hang in a host credential helper (gh's hangs for minutes without a
    keyring)."""
    hanging = tmp_path / "hang.sh"
    hanging.write_text("#!/bin/sh\nsleep 30\n")
    hanging.chmod(0o755)
    env = {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "credential.helper",
        "GIT_CONFIG_VALUE_0": f"!{hanging}",
    }
    started = time.monotonic()
    result = run_git(
        ["config", "--get-all", "credential.helper"],
        cwd=tmp_path,
        env=env,
        check=False,
    )
    assert result.stdout.splitlines()[-1] == ""
    # The helper list resets after the caller's entry, so the hang never runs.
    helpers = run_git(["credential", "fill"], cwd=tmp_path, env=env, check=False)
    assert time.monotonic() - started < 5
    assert not helpers.ok


def test_run_git_raises_git_error_on_a_bad_revision(tmp_path: Path) -> None:
    git("init", "-b", "main", cwd=tmp_path)

    with pytest.raises(UnprocessableError):
        run_git(["rev-parse", "no-such-committish"], cwd=tmp_path)
