"""One shared pixi environment per lock hash, installed once under an `flock`."""

import asyncio
import contextlib
import fcntl
import logging
import os
import shutil
import stat
import time
from pathlib import Path
from typing import IO, Protocol

from pydantic import BaseModel, ConfigDict

from runner._checkpoint import checkpoint
from runner._errors import EnvBusyError, EnvInstallError, ExecutorError, NoLockfileError
from runner.calls._call import Call, collect
from runner.calls._executor import Executor
from runner.pixi import (
    ENV_READY_FILE,
    REASON_NO_LOCKFILE,
    EnvSnapshot,
    PixiLayout,
    read_env,
)
from runner.plugin.pypsa_app_snapshot import NOT_THERE, open_parent

logger = logging.getLogger(__name__)

DEFAULT_INSTALL_TIMEOUT = 1800
INSTALL_OUTPUT_CAP = 1_048_576
POLL_INTERVAL = 2.0
# Extra polling time past the install timeout.
DEADLINE_GRACE = 60
_FAILURE_TAIL = 2000
READY_TOUCH_INTERVAL = 3600


class EnvRef(BaseModel):
    model_config = ConfigDict(frozen=True)

    hash: str
    manifest_path: str


class EnvSurface(Protocol):
    async def ensure_env(self, workdir: str) -> EnvRef: ...


class DisabledEnvs:
    async def ensure_env(self, workdir: str) -> EnvRef:  # noqa: ARG002 protocol arg
        msg = "Code execution is disabled on this instance."
        raise ExecutorError(msg)


def discard_project_env(workdir: Path) -> None:
    """Remove the project's own environments under `.pixi`, unless it is a symlink.

    Only the folders go (`envs` and pixi's other state); plain files stay, since
    a workflow may track some there (a `.gitignore`, a `config.toml`). The
    folder itself goes once it is empty.
    """
    with (
        contextlib.suppress(FileNotFoundError),
        open_parent(workdir, ".pixi") as (parent, name),
    ):
        try:
            fd = os.open(
                name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent
            )
        except OSError as exc:
            if exc.errno not in NOT_THERE:
                raise
            if stat.S_ISLNK(os.lstat(name, dir_fd=parent).st_mode):
                logger.warning("not removing %s: it is a symlink", workdir / name)
            return
        try:
            with os.scandir(fd) as entries:
                folders = [e.name for e in entries if e.is_dir(follow_symlinks=False)]
            for folder in folders:
                with contextlib.suppress(FileNotFoundError):
                    shutil.rmtree(folder, dir_fd=fd)
        finally:
            os.close(fd)
        with contextlib.suppress(OSError):
            os.rmdir(name, dir_fd=parent)


def _touch_ready(ready: Path) -> None:
    """Mark the env used, at most hourly, so the site sweep sees it as live."""
    now = time.time()
    with contextlib.suppress(OSError):
        if now - ready.stat().st_mtime >= READY_TOUCH_INTERVAL:
            os.utime(ready, (now, now))


def _rmtree(path: Path) -> None:
    with contextlib.suppress(FileNotFoundError):
        shutil.rmtree(path)


class EnvStore:
    def __init__(
        self,
        layout: PixiLayout,
        executor: Executor,
        pixi_path: str = "pixi",
        install_timeout: int = DEFAULT_INSTALL_TIMEOUT,
    ) -> None:
        self._layout = layout
        self._executor = executor
        self._pixi_path = pixi_path
        self._install_timeout = install_timeout

    async def ensure_env(self, workdir: str) -> EnvRef:
        # Refuses a planted symlink, whose target would land in the shared store.
        snap = await asyncio.to_thread(read_env, Path(workdir))
        if snap is None:
            raise NoLockfileError(REASON_NO_LOCKFILE)
        digest = snap.digest
        envs = Path(self._layout.envs_dir)
        env_dir = envs / digest
        ready = env_dir / ENV_READY_FILE
        lock = envs / f"{digest}.lock"

        async def finish() -> EnvRef:
            await asyncio.to_thread(discard_project_env, snap.workdir)
            return EnvRef(hash=digest, manifest_path=str(env_dir / snap.manifest))

        async def reuse() -> bool:
            """Touch `ready`, then confirm it is there, a sweep may remove the env."""
            if not await asyncio.to_thread(ready.exists):
                return False
            await asyncio.to_thread(_touch_ready, ready)
            checkpoint("runner.envstore.ready_touched")
            return await asyncio.to_thread(ready.exists)

        if await reuse():
            return await finish()

        deadline = time.monotonic() + self._install_timeout + DEADLINE_GRACE
        while time.monotonic() < deadline:
            fd = await asyncio.to_thread(self._try_lock, lock)
            if fd is None:
                if await reuse():
                    return await finish()
                await asyncio.sleep(POLL_INTERVAL)
                continue
            try:
                # A previous holder may have finished already.
                if not await asyncio.to_thread(ready.exists):
                    await self._install(snap, env_dir, ready)
            finally:
                await asyncio.to_thread(self._unlock, fd)
            await asyncio.to_thread(_touch_ready, ready)
            return await finish()
        msg = "another install of this environment did not finish in time"
        raise EnvBusyError(msg)

    @staticmethod
    def _try_lock(lock: Path) -> IO[str] | None:
        """Take the exclusive lock without blocking, `None` if held."""
        lock.parent.mkdir(parents=True, exist_ok=True)
        # A fresh open per attempt, since flock only conflicts across descriptions.
        handle = lock.open("a")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.close()
            return None
        except BaseException:
            handle.close()
            raise
        return handle

    @staticmethod
    def _unlock(handle: IO[str]) -> None:
        try:
            fcntl.flock(handle, fcntl.LOCK_UN)
        finally:
            handle.close()

    async def _install(self, snap: EnvSnapshot, env_dir: Path, ready: Path) -> None:
        try:
            await self._run_install(snap, env_dir)
            await asyncio.to_thread(ready.write_text, snap.digest)
        except BaseException:
            await asyncio.to_thread(_rmtree, env_dir)
            raise

    async def _run_install(self, snap: EnvSnapshot, env_dir: Path) -> None:
        await asyncio.to_thread(self._prepare, snap, env_dir)
        result = await collect(
            self._executor,
            Call(
                argv=[
                    "env",
                    f"PIXI_CACHE_DIR={self._layout.cache_dir}",
                    self._pixi_path,
                    "install",
                    "--locked",
                ],
                cwd=env_dir,
                timeout=self._install_timeout,
                output_cap=INSTALL_OUTPUT_CAP,
                job="install",
            ),
        )
        if result.exit_code != 0 or result.timed_out:
            how = (
                f"timed out after {self._install_timeout} s"
                if result.timed_out
                else f"exit {result.exit_code}"
            )
            tail = (result.stderr + result.stdout)[-_FAILURE_TAIL:]
            logger.warning(
                "pixi install failed: %s",
                tail,
                extra={"workdir": str(snap.workdir), "env_hash": env_dir.name},
            )
            msg = f"pixi install --locked failed for the workflow environment ({how})"
            raise EnvInstallError(msg)

    @staticmethod
    def _prepare(snap: EnvSnapshot, env_dir: Path) -> None:
        _rmtree(env_dir)
        env_dir.mkdir(parents=True)
        for f in snap.files:
            target = env_dir / f.name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(f.data)
            target.chmod(f.mode)
