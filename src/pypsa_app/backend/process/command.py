"""The one place a one-shot subprocess runs from in the backend.

`run_command` owns the policy every call site used to reimplement on its own:
timeout, output limit, environment overrides layered over the inherited environment,
and one error family. `run_watched` runs a child under a memory and time limit.
`spawn_service` starts the one long-running child (the local agent) and hands it
back. `run_git` layers git's fixed commit identity and terminal-prompt
suppression on top of it, for the read-only diff machinery.

`src/runner` is the one exception: it owns its own runner at its own process
boundary.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import os
import selectors
import signal
import subprocess
import tempfile
import time
from dataclasses import dataclass
from typing import IO, TYPE_CHECKING, BinaryIO, Literal, cast

import psutil

from pypsa_app.backend.errors import (
    OutputLimitError,
    UnavailableError,
    UnprocessableError,
)
from runner import GIT_ENV_NAMES, hardened_env

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence
    from pathlib import Path

# A generic command's ceiling.
GIT_TIMEOUT = 120.0
# The most stdout a command's caller holds, unless it says otherwise.
MAX_OUTPUT = 64 * 1024 * 1024
# What one read takes from a pipe, and how much of the end of stderr is kept.
_CHUNK = 64 * 1024

# The identity a handful of git commands insist on, harmless for the rest.
GIT_APP_NAME = "pypsa-app"
GIT_APP_EMAIL = "pypsa-app@localhost"
_GIT_IDENTITY = ("-c", f"user.email={GIT_APP_EMAIL}", "-c", f"user.name={GIT_APP_NAME}")

# For calls whose result must depend on neither the host's nor the repo's settings.
_ISOLATED_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_NO_REPLACE_OBJECTS": "1",
    # A fetch of a missing object could run the repo's `core.sshCommand`.
    "GIT_NO_LAZY_FETCH": "1",
}
# The two files are named because git reads them from XDG without any config.
_ISOLATED_ARGS = (
    "--git-dir=.git",
    "--work-tree=.",
    "-c",
    f"core.excludesFile={os.devnull}",
    "-c",
    f"core.attributesFile={os.devnull}",
    "-c",
    "i18n.commitEncoding=UTF-8",
)


# How often a watched child's memory is read, in seconds.
_WATCH_STEP = 0.1
_STDERR_TAIL = 8 * 1024


@dataclass(frozen=True)
class CommandResult:
    """A finished subprocess: its argv, exit code, and captured output."""

    argv: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0


def run_command(  # noqa: PLR0913  # keyword-only options of one subprocess
    argv: Sequence[str],
    *,
    cwd: Path,
    timeout: float,
    env: Mapping[str, str] | None = None,
    check: bool = True,
    inherit: Collection[str] | None = None,
    exact: bool = False,
    stdin: bytes | BinaryIO | None = None,
    stdout: BinaryIO | None = None,
    max_output: int = MAX_OUTPUT,
) -> CommandResult:
    """Run `argv` in `cwd`, capturing its output.

    `env` overrides are layered over the inherited environment; callers pass
    overrides, never a full environment. `inherit` names the inherited
    variables to keep, None keeps all. Non-zero exit with `check=True`
    raises `UnprocessableError`, its message the stripped stderr (or a generic
    one when stderr is empty). A missing binary or unreadable `cwd` raises it too
    when `check`, else comes back as a `returncode=127` result. A timeout
    always raises `UnavailableError`, `check` or not. `exact` decodes stdout as
    a file name, so a path read from it names the same file when passed back.
    `stdin` is the input, as bytes or an open file read from its position.
    `stdout` is an open file that takes the output, the result's is then empty.

    Captured stdout past `max_output` bytes raises `OutputLimitError`, `check` or
    not, and of stderr the last 64 KiB are kept. The child leads a process group
    of its own, which is killed whole at the timeout, at the limit and when the
    call is interrupted.
    """
    if isinstance(stdin, bytes):
        with tempfile.TemporaryFile() as spool:
            spool.write(stdin)
            spool.seek(0)
            return run_command(
                argv,
                cwd=cwd,
                timeout=timeout,
                env=env,
                check=check,
                inherit=inherit,
                exact=exact,
                stdin=spool,
                stdout=stdout,
                max_output=max_output,
            )
    full_env = None
    if env or inherit is not None:
        kept = {k: v for k, v in os.environ.items() if inherit is None or k in inherit}
        full_env = {**kept, **(env or {})}
    try:
        returncode, raw_out, raw_err = _communicate(
            argv,
            cwd=cwd,
            env=full_env,
            stdin=stdin,
            stdout=stdout,
            timeout=timeout,
            max_output=max_output,
        )
    except subprocess.TimeoutExpired as exc:
        msg = f"{argv[0]} timed out after {timeout:g}s"
        raise UnavailableError(msg) from exc
    except OSError as exc:
        if check:
            raise UnprocessableError(str(exc)) from exc
        return CommandResult(
            argv=tuple(argv), returncode=127, stdout="", stderr=str(exc)
        )
    if exact:
        out, stderr = os.fsdecode(raw_out), raw_err.decode(errors="replace")
    else:
        out, stderr = _text(raw_out), _text(raw_err)
    if check and returncode != 0:
        message = stderr.strip() or f"{argv[0]} failed (exit {returncode})"
        raise UnprocessableError(message)
    return CommandResult(
        argv=tuple(argv), returncode=returncode, stdout=out, stderr=stderr
    )


def _communicate(
    argv: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str] | None,
    stdin: BinaryIO | None,
    stdout: BinaryIO | None,
    timeout: float,
    max_output: int,
) -> tuple[int, bytes, bytes]:
    """Run `argv` to its end and return its exit code, stdout and end of stderr."""
    deadline = time.monotonic() + timeout
    out, err = bytearray(), bytearray()
    with subprocess.Popen(  # noqa: S603
        argv,
        cwd=cwd,
        env=env,
        stdin=stdin,
        stdout=stdout or subprocess.PIPE,
        stderr=subprocess.PIPE,
        # So that a kill takes along what the child started.
        start_new_session=True,
    ) as child:
        try:
            _read_pipes(child, out, err, timeout, deadline, max_output)
            child.wait(max(0, deadline - time.monotonic()))
        except BaseException:
            # macOS answers EPERM for a group of only dying processes.
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(child.pid, signal.SIGKILL)
            child.wait()
            raise
    return child.returncode, bytes(out), bytes(err)


def _read_pipes(
    child: subprocess.Popen[bytes],
    out: bytearray,
    err: bytearray,
    timeout: float,
    deadline: float,
    max_output: int,
) -> None:
    """Fill `out` and the end of `err` until both pipes of `child` close."""
    argv = cast("Sequence[str]", child.args)
    with selectors.DefaultSelector() as selector:
        if child.stdout:
            selector.register(child.stdout, selectors.EVENT_READ, out)
        selector.register(cast("IO[bytes]", child.stderr), selectors.EVENT_READ, err)
        while selector.get_map():
            if (left := deadline - time.monotonic()) <= 0:
                raise subprocess.TimeoutExpired(argv, timeout)
            for key, _ in selector.select(left):
                chunk = os.read(key.fd, _CHUNK)
                if not chunk:
                    selector.unregister(key.fileobj)
                    continue
                key.data.extend(chunk)
                if key.data is err:
                    del err[:-_CHUNK]
                elif len(out) > max_output:
                    msg = f"{argv[0]} printed more than {max_output} bytes"
                    raise OutputLimitError(msg)


def _text(data: bytes) -> str:
    """Decode output as `subprocess` does in text mode, with universal newlines."""
    # Passing "locale" as the encoding would ignore UTF-8 mode.
    return io.TextIOWrapper(io.BytesIO(data), errors="replace").read()


@dataclass(frozen=True)
class WatchedResult:
    """A watched subprocess that ended, by itself or stopped at a limit."""

    returncode: int
    stopped: Literal["memory", "timeout"] | None
    peak_rss: int
    stderr: str


def run_watched(
    argv: Sequence[str],
    *,
    cwd: Path,
    timeout: float,
    memory_limit: int,
    inherit: Collection[str],
    stdin: bytes,
) -> WatchedResult:
    """Run `argv` in `cwd`, killing it above `memory_limit` or past `timeout`.

    The limit is on resident memory in bytes. The child's stdin stays open until it
    ends, so an end of file there means the parent died. A command that cannot be
    started raises `UnavailableError`.
    """
    env = {k: v for k, v in os.environ.items() if k in inherit}
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        try:
            child = subprocess.Popen(  # noqa: S603
                argv,
                cwd=cwd,
                env=env,
                stdin=subprocess.PIPE,
                stdout=out,
                stderr=err,
                # A Ctrl-C in the terminal then reaches this process alone.
                start_new_session=True,
                bufsize=0,
            )
        except OSError as exc:
            msg = "the program could not be started"
            raise UnavailableError(msg) from exc
        pipe = cast("IO[bytes]", child.stdin)
        try:
            stopped, peak_rss = _watch(child, pipe, stdin, timeout, memory_limit)
        finally:
            child.kill()
            child.wait()
            pipe.close()
        err.seek(max(0, err.seek(0, os.SEEK_END) - _STDERR_TAIL))
        stderr = err.read().decode(errors="replace")
    return WatchedResult(
        returncode=child.returncode,
        stopped=stopped,
        peak_rss=peak_rss,
        stderr=stderr,
    )


def _watch(
    child: subprocess.Popen[bytes],
    pipe: IO[bytes],
    stdin: bytes,
    timeout: float,
    memory_limit: int,
) -> tuple[Literal["memory", "timeout"] | None, int]:
    """Feed `child` until it ends, and return the limit it broke and its peak RSS."""
    deadline = time.monotonic() + timeout
    process = psutil.Process(child.pid)
    pending = memoryview(stdin)
    # A blocking write to a child that does not read would stop the watching.
    os.set_blocking(pipe.fileno(), False)
    peak_rss = 0
    while child.poll() is None:
        if pending:
            try:
                # `write` returns None when the pipe is full.
                pending = pending[pipe.write(pending) or 0 :]
            except BrokenPipeError:
                pending = pending[:0]
        # A child that just ended has no memory left to read.
        with contextlib.suppress(psutil.NoSuchProcess):
            rss = process.memory_info().rss
            peak_rss = max(peak_rss, rss)
            if rss > memory_limit:
                return "memory", peak_rss
        if time.monotonic() >= deadline:
            return "timeout", peak_rss
        with contextlib.suppress(subprocess.TimeoutExpired):
            child.wait(_WATCH_STEP)
    return None, peak_rss


def physical_memory() -> int:
    """Return the memory of the machine in bytes, not the limit of a container."""
    return psutil.virtual_memory().total


def run_git(  # noqa: PLR0913  # keyword-only options of one subprocess
    args: Sequence[str],
    *,
    cwd: Path,
    timeout: float = GIT_TIMEOUT,
    env: Mapping[str, str] | None = None,
    check: bool = True,
    exact: bool = False,
    stdin: bytes | BinaryIO | None = None,
    stdout: BinaryIO | None = None,
    isolated: bool = False,
    max_output: int = MAX_OUTPUT,
) -> CommandResult:
    """Run a git command in `cwd` under the app's fixed commit identity.

    Terminal prompts and credential helpers are always disabled, so a private
    url fails instead of hanging a background flow on a prompt or a helper,
    and the git hardening always applies, whatever `env` says. Of the inherited
    environment only `GIT_ENV_NAMES` reach git. `isolated` reads the repository
    at `cwd/.git` without global or system config, ignore or attributes files, or
    replace refs, and never fetches a missing object. `max_output` and the errors
    raised are those of `run_command`.
    """
    overrides = {"GIT_TERMINAL_PROMPT": "0", **(env or {})}
    if isolated:
        overrides.update(_ISOLATED_ENV)
        args = [*_ISOLATED_ARGS, *args]
    full_env = hardened_env(overrides)
    return run_command(
        ["git", *_GIT_IDENTITY, *args],
        cwd=cwd,
        timeout=timeout,
        env=full_env,
        check=check,
        inherit=GIT_ENV_NAMES,
        exact=exact,
        stdin=stdin,
        stdout=stdout,
        max_output=max_output,
    )


async def spawn_service(
    argv: Sequence[str], *, env: Mapping[str, str]
) -> asyncio.subprocess.Process:
    """Start a long-running child, inheriting stdio, and return it to the caller."""
    return await asyncio.create_subprocess_exec(
        *argv,
        env={**os.environ, **env},
    )


__all__ = [
    "GIT_TIMEOUT",
    "MAX_OUTPUT",
    "CommandResult",
    "WatchedResult",
    "physical_memory",
    "run_command",
    "run_git",
    "run_watched",
    "spawn_service",
]
