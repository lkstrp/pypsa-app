"""Host-side files, commands and the launch window shared by local transports.

`LocalFiles` is the base of `ProcessTransport` and the microVM transport, whose
runs both live on host paths. Liveness, termination and release stay with the
subclasses.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import os
import shutil
import stat
import time
from pathlib import Path
from typing import TYPE_CHECKING

from runner import _control as control
from runner._env import ceiling_env, subprocess_env
from runner._errors import TransportError
from runner._transport import CommandResult, Transport

if TYPE_CHECKING:
    from collections.abc import Mapping

# No file at the path, or nothing there a read may follow or open.
# A guest can also take the permissions off its own control directory.
_MISSING_ERRNOS = frozenset(
    {errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.ENXIO, errno.EACCES}
)


def _regular(path: str) -> os.stat_result | None:
    """`lstat` of `path` if it is a regular file, else `None`."""
    try:
        info = os.lstat(path)
    except OSError as exc:
        if exc.errno in _MISSING_ERRNOS:
            return None
        raise
    return info if stat.S_ISREG(info.st_mode) else None


class LocalFiles(Transport):
    """Runs commands and touches files on the local machine."""

    def __init__(
        self, launch_timeout: float, *, env: Mapping[str, str] | None = None
    ) -> None:
        # Environment of every subprocess, the filtered parent's when not given.
        self._env = subprocess_env() if env is None else env
        # How long a launched run may lack a pid file before it reads as never started.
        self._launch_timeout = launch_timeout

    async def run(
        self,
        cmd: str,
        *,
        cwd: str | None = None,
        timeout: float | None = None,  # noqa: ASYNC109 passed to asyncio.wait_for, not a context manager
    ) -> CommandResult:
        env = dict(self._env)
        if cwd is not None:
            env |= ceiling_env(cwd)
        proc = await asyncio.create_subprocess_exec(
            "bash",
            "-c",
            cmd,
            cwd=cwd,
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except TimeoutError as exc:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
            msg = f"command timed out after {timeout}s: {cmd}"
            raise TransportError(msg) from exc
        exit_status = proc.returncode if proc.returncode is not None else -1
        return CommandResult(
            exit_status=exit_status,
            stdout=stdout.decode("utf-8", errors="replace"),
            stderr=stderr.decode("utf-8", errors="replace"),
        )

    async def write_file(
        self,
        path: str,
        content: str,
        *,
        executable: bool = False,
        private: bool = False,
    ) -> None:
        def _write() -> None:
            p = Path(path)
            p.parent.mkdir(parents=True, exist_ok=True)
            if private:
                # Created 0600, so the content is never readable at a wider mode.
                p.unlink(missing_ok=True)
                fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w") as f:
                    f.write(content)
                return
            p.write_text(content)
            if executable:
                p.chmod(0o755)

        await asyncio.to_thread(_write)

    async def read_range(self, path: str, offset: int, limit: int) -> bytes:
        def _read() -> bytes:
            # A guest writes here, so never follow a link or block on a FIFO.
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            except OSError as exc:
                if exc.errno in _MISSING_ERRNOS:
                    return b""
                raise
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    return b""
                os.lseek(fd, offset, os.SEEK_SET)
                with os.fdopen(fd, "rb", closefd=False) as f:
                    return f.read(limit)
            finally:
                os.close(fd)

        return await asyncio.to_thread(_read)

    async def file_size(self, path: str) -> int | None:
        def _size() -> int | None:
            info = _regular(path)
            return None if info is None else info.st_size

        return await asyncio.to_thread(_size)

    async def list_dir(self, path: str) -> list[str]:
        def _list() -> list[str]:
            p = Path(path)
            if not p.is_dir():
                return []
            return [child.name for child in p.iterdir()]

        return await asyncio.to_thread(_list)

    async def age(self, path: str) -> float | None:
        def _age() -> float | None:
            info = _regular(path)
            return None if info is None else time.time() - info.st_mtime

        return await asyncio.to_thread(_age)

    async def remove_tree(self, path: str) -> None:
        await asyncio.to_thread(shutil.rmtree, path, ignore_errors=True)

    async def _launching(self, job_id: str, workdir: str) -> bool:
        """Whether `run.sh` is young enough that its pid file may still appear."""
        marker = str(control.control_file(workdir, job_id, control.RUN_SCRIPT))
        age = await self.age(marker)
        return age is not None and age < self._launch_timeout
