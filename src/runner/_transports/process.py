"""Transport that runs commands and touches files on the local machine."""

from __future__ import annotations

import asyncio
import math
import os
import signal
import subprocess
import time
from typing import TYPE_CHECKING, Any

from runner import _control as control
from runner._env import ceiling_env
from runner._errors import TransportError
from runner._transport import PS_COMMAND, finish_spawn, run_groups
from runner._transports.local_files import LocalFiles

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

# Runs the script and a deadline watchdog in one process group. The watchdog
# ignores TERM so its group-wide TERM does not stop it before the KILL. The
# script runs in the foreground: bash then holds the TERM trap until it exits,
# whereas a trap interrupting `wait` can lose the exit status and hang the next
# `wait` forever. A terminate signals the whole group, so the trap only records
# it. It goes in before anything is spawned, as an earlier TERM would kill the
# supervisor and leave the watchdog running until the deadline.
_SUPERVISOR = """
termed=
trap 'termed=1' TERM
(
  trap '' TERM
  sleep "$2"
  kill -TERM 0
  sleep "$3"
  kill -KILL 0
) &
dog=$!
if [ -z "$termed" ]; then
  bash "$1"
  status=$?
else
  status=143
fi
kill -STOP "$dog" 2>/dev/null
pkill -KILL -P "$dog" 2>/dev/null
kill -KILL "$dog" 2>/dev/null
if [ -n "$termed" ]; then
  ( trap '' TERM; sleep "$3"; kill -KILL 0 ) &
fi
exit "$status"
"""

_SUPERVISOR_NAME = "pypsa-run"

_PS_TIMEOUT = 10
# How long `confirm_stopped` waits for a signalled group, and between its looks.
_STOP_TIMEOUT = 5.0
_STOP_POLL = 0.1


class ProcessTransport(LocalFiles):
    """Executes everything as a subprocess of the current machine."""

    def __init__(
        self,
        launch_timeout: float,
        *,
        env: Mapping[str, str] | None = None,
        duration_grace: float = 30.0,
    ) -> None:
        super().__init__(launch_timeout, env=env)
        # Seconds between the deadline's TERM and the final KILL.
        self._duration_grace = duration_grace
        # Detached runs we spawned, kept so we can reap them. An unreaped
        # child lingers as a zombie whose group leader still answers
        # `killpg(.., 0)`, masking a killed run as alive (see `_signal`).
        self._spawned: dict[int, subprocess.Popen[Any]] = {}
        # Groups `terminate` signalled, by `(job_id, workdir)`, until a stop is
        # confirmed. The signal can end the script they were found by first.
        self._signalled: dict[tuple[str, str], list[int]] = {}

    async def spawn_detached(
        self,
        script: str,
        *,
        job_id: str,  # noqa: ARG002 unused, the script path and pid file identify it
        workdir: str,
        max_duration: float | None = None,
    ) -> None:
        # Own session instead of nohup, macOS nohup dies with "can't detach
        # from console" under launchd services such as the CI runner.
        # Drop any that have since finished so the map stays bounded and
        # their zombies get reaped (poll()) rather than masking a run's group.
        for done in [p for p, proc in self._spawned.items() if proc.poll() is not None]:
            del self._spawned[done]
        argv = ["bash", script]
        if max_duration is not None:
            argv = [
                "bash",
                "-c",
                _SUPERVISOR,
                _SUPERVISOR_NAME,
                script,
                str(math.ceil(max_duration)),
                str(self._duration_grace),
            ]

        async def start() -> None:
            proc = await asyncio.to_thread(
                subprocess.Popen,
                argv,
                cwd=workdir,
                env={**self._env, **ceiling_env(workdir)},
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            self._spawned[proc.pid] = proc

        await finish_spawn(start())

    async def holds(self, job_id: str, workdir: str) -> bool:
        return bool(await self._groups(job_id, workdir))

    async def held(self, job_ids: Collection[str], workdir: str) -> set[str]:
        """Answer `holds` for many runs with one process listing."""
        if not job_ids:
            return set()
        listing = await self._processes()
        return {
            job_id
            for job_id in job_ids
            if await self._groups(job_id, workdir, listing=listing)
        }

    async def is_alive(self, job_id: str, workdir: str) -> bool:
        if await self._groups(job_id, workdir):
            return True
        pid = await self.read_pid(job_id, workdir)
        if pid is None:
            return await self._launching(job_id, workdir)
        return await self._signal(pid, 0)

    async def terminate(
        self, job_id: str, workdir: str, *, force: bool = False
    ) -> bool:
        sig = signal.SIGKILL if force else signal.SIGTERM
        groups = await self._groups(job_id, workdir)
        if groups:
            self._signalled[job_id, workdir] = groups
            return any([await self._signal(g, sig, is_group=True) for g in groups])
        pid = await self.read_pid(job_id, workdir)
        if pid is None:
            return False
        return await self._signal(pid, sig)

    async def confirm_stopped(self, job_id: str, workdir: str) -> None:
        """Wait for the run's groups to be gone, as a KILL takes a moment."""
        deadline = time.monotonic() + _STOP_TIMEOUT
        while groups := await self._groups(job_id, workdir):
            if time.monotonic() >= deadline:
                msg = f"process group {groups[0]} is still running"
                raise TransportError(msg)
            await asyncio.sleep(_STOP_POLL)
        self._signalled.pop((job_id, workdir), None)

    async def _processes(self) -> str:
        """Return this machine's `PS_COMMAND` output."""
        try:
            result = await self.run(PS_COMMAND, timeout=_PS_TIMEOUT)
        except OSError as exc:
            msg = f"cannot list processes: {exc}"
            raise TransportError(msg) from exc
        if result.exit_status != 0:
            msg = f"cannot list processes: {result.stderr.strip()}"
            raise TransportError(msg)
        return result.stdout

    async def _groups(
        self, job_id: str, workdir: str, *, listing: str | None = None
    ) -> list[int]:
        """Process groups running this run's script, found without its files.

        `listing` is a `_processes` answer to look in, a fresh one by default.
        """
        script = str(control.control_file(workdir, job_id, control.RUN_SCRIPT))
        if listing is None:
            listing = await self._processes()
        signalled = self._signalled.get((job_id, workdir), ())
        # The supervisor's delayed KILL outlives a stopped run, and is not the run.
        watchdog = (f" {_SUPERVISOR_NAME} {script} ", f" sleep {self._duration_grace}")
        listing = "\n".join(
            line
            for line in listing.splitlines()
            if watchdog[0] not in line and not line.endswith(watchdog[1])
        )
        groups = set(run_groups(listing, script, signalled))
        # A supervisor that has not started its script yet is not listed by it.
        groups.update(
            pid
            for pid, proc in list(self._spawned.items())
            if isinstance(proc.args, list)
            and script in proc.args
            and proc.poll() is None
        )
        return sorted(groups)

    async def release(self, job_id: str, workdir: str) -> None:
        """Do nothing: a plain process needs no resource release beyond exiting."""

    async def _signal(self, pid: int, sig: int, *, is_group: bool = False) -> bool:
        def _kill() -> bool:
            # Reap first if this is one of ours and it has exited, else its
            # zombie leader would still answer killpg and read as alive.
            proc = self._spawned.get(pid)
            if proc is not None and proc.poll() is not None:
                del self._spawned[pid]
            try:
                # A found group may outlive its leader, which `getpgid` needs.
                os.killpg(pid if is_group else os.getpgid(pid), sig)
            except ProcessLookupError:
                return False
            return True

        return await asyncio.to_thread(_kill)

    async def probe(self) -> str | None:
        """Local execution is always reachable."""
        return None
