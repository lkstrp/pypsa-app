"""The one place a one-shot subprocess runs from in the backend.

`run_command` owns the policy every call site used to reimplement on its own:
timeout, environment overrides layered over the inherited environment, and one
error family. `spawn_service` starts the one long-running child (the local
agent) and hands it back. `run_git` layers git's fixed commit identity and
terminal-prompt suppression on top of it, for the read-only diff machinery.

`src/runner` is the one exception: it owns its own runner at its own process
boundary.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pypsa_app.backend.errors import UnavailableError, UnprocessableError
from runner import GIT_ENV_NAMES, hardened_env

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence
    from pathlib import Path

# A generic command's ceiling.
GIT_TIMEOUT = 120.0

# The identity a handful of git commands insist on, harmless for the rest.
_GIT_IDENTITY = ("-c", "user.email=pypsa-app@localhost", "-c", "user.name=pypsa-app")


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


def run_command(
    argv: Sequence[str],
    *,
    cwd: Path,
    timeout: float,
    env: Mapping[str, str] | None = None,
    check: bool = True,
    inherit: Collection[str] | None = None,
    exact: bool = False,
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
    """
    full_env = None
    if env or inherit is not None:
        kept = {k: v for k, v in os.environ.items() if inherit is None or k in inherit}
        full_env = {**kept, **(env or {})}
    try:
        result = subprocess.run(  # noqa: S603
            argv,
            cwd=cwd,
            env=full_env,
            capture_output=True,
            text=not exact,
            errors=None if exact else "replace",
            timeout=timeout,
            check=False,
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
    stdout, stderr = result.stdout, result.stderr
    if exact:
        stdout, stderr = os.fsdecode(stdout), stderr.decode(errors="replace")
    if check and result.returncode != 0:
        message = stderr.strip() or f"{argv[0]} failed (exit {result.returncode})"
        raise UnprocessableError(message)
    return CommandResult(
        argv=tuple(argv),
        returncode=result.returncode,
        stdout=stdout,
        stderr=stderr,
    )


def run_git(
    args: Sequence[str],
    *,
    cwd: Path,
    timeout: float = GIT_TIMEOUT,
    env: Mapping[str, str] | None = None,
    check: bool = True,
    exact: bool = False,
) -> CommandResult:
    """Run a git command in `cwd` under the app's fixed commit identity.

    Terminal prompts and credential helpers are always disabled, so a private
    url fails instead of hanging a background flow on a prompt or a helper,
    and the git hardening always applies, whatever `env` says. Of the inherited
    environment only `GIT_ENV_NAMES` reach git. Raises
    `UnprocessableError` or `UnavailableError`, as `run_command` does.
    """
    full_env = hardened_env({"GIT_TERMINAL_PROMPT": "0", **(env or {})})
    return run_command(
        ["git", *_GIT_IDENTITY, *args],
        cwd=cwd,
        timeout=timeout,
        env=full_env,
        check=check,
        inherit=GIT_ENV_NAMES,
        exact=exact,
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
    "CommandResult",
    "run_command",
    "run_git",
    "spawn_service",
]
