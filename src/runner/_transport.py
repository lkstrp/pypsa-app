"""The abstract execution boundary every runner command runs through.

A `Transport` is the seam between backend orchestration (`ShellBackend`, built
on top of it) and where a command actually executes. Swapping the transport
swaps the target without touching orchestration code. `FakeTransport`
(`tests/support/fakes/transport.py`) swaps it again for tests that need neither a
real filesystem nor real processes.

Liveness, termination and release take `(job_id, workdir)` rather than a raw
pid. The microVM transport resolves a run to a named VM that never maps
onto a host pid at all, while `ProcessTransport` still reads the pid the
wrapper wrote into the run's control directory and signals the process group
it names, after looking for the run's script among the processes. `read_pid` and
`run_groups` are the pieces of that lookup the process transports share.
"""

from __future__ import annotations

import asyncio
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from runner import _control as control

if TYPE_CHECKING:
    from collections.abc import Collection, Coroutine

    from runner._models import JobCreate, UsageSample, ViewRootStatus


# A C locale would print a non-ASCII workdir as `?`. Only the user's own processes,
# as another account on a login node can run one with the same arguments.
PS_COMMAND = 'LC_ALL=C.UTF-8 ps -ww -u "$(id -u)" -o pgid= -o stat= -o args='


async def finish_spawn(spawn: Coroutine[Any, Any, object]) -> None:
    """Run `spawn` to its end even when cancelled, then re-raise.

    An abandoned spawn can start its job after the caller's cleanup looked.
    """
    task = asyncio.ensure_future(spawn)
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.wait([task])
        if not task.cancelled():
            task.exception()  # retrieved, the cancellation wins
        raise


def run_groups(
    ps_output: str, script: str, signalled: Collection[int] = ()
) -> list[int]:
    """Process groups running `bash <script>`, from `PS_COMMAND`'s output.

    The arguments must be equal, not contain it, as the command that looks may
    name the path itself. A group in `signalled` counts while any member lives,
    since a signal can end the script and leave its children.
    """
    wanted = f"bash {script}"
    groups = set()
    for line in ps_output.splitlines():
        pgid, stat, *args = line.split(None, 2)
        found = args == [wanted] or int(pgid) in signalled
        if found and not stat.startswith("Z") and int(pgid) > 1:
            groups.add(int(pgid))
    return sorted(groups)


@dataclass(frozen=True)
class VmHealth:
    """What a microVM transport reports of its guest image, sizing and host."""

    kvm_available: bool
    image_digest: str | None
    vm_cpus: int
    call_cpus: dict[str, int]
    vm_memory_mib: int
    max_vms: int
    host_memory_mib: int
    view_roots: list[ViewRootStatus]


@dataclass(frozen=True)
class CommandResult:
    """The outcome of a `Transport.run` call, exit status plus captured output."""

    exit_status: int
    stdout: str
    stderr: str


class Transport(ABC):
    """Where a command runs and files live.

    Every method is async. `TransportError` is reserved for connection,
    timeout or remote failures. A command that ran and exited non-zero comes
    back as a `CommandResult`, never an exception.
    """

    @abstractmethod
    async def run(
        self,
        cmd: str,
        *,
        cwd: str | None = None,
        timeout: float | None = None,  # noqa: ASYNC109 implementations pass this to asyncio.wait_for
    ) -> CommandResult:
        """Run `cmd` and capture its exit status, stdout and stderr."""
        ...

    @abstractmethod
    async def spawn_detached(
        self,
        script: str,
        *,
        job_id: str,
        workdir: str,
        max_duration: float | None = None,
    ) -> None:
        """Launch `script` in its own session, no stdio attached, return at once."""
        ...

    @abstractmethod
    async def write_file(
        self,
        path: str,
        content: str,
        *,
        executable: bool = False,
        private: bool = False,
    ) -> None:
        """Write `content` to `path`, creating parent directories as needed.

        `private` makes the file mode 0600, readable by its owner only.
        """
        ...

    @abstractmethod
    async def read_range(self, path: str, offset: int, limit: int) -> bytes:
        """Read up to `limit` bytes starting at `offset`.

        Returns `b""` when the file is missing or `offset` is past its end.
        """
        ...

    @abstractmethod
    async def file_size(self, path: str) -> int | None:
        """Return the size of `path` in bytes, or `None` if it does not exist."""
        ...

    @abstractmethod
    async def list_dir(self, path: str) -> list[str]:
        """Names of `path`'s direct children, or `[]` if it does not exist."""
        ...

    @abstractmethod
    async def age(self, path: str) -> float | None:
        """Seconds since `path` was last modified, by the transport's own clock.

        `None` when it does not exist. The clock is the transport's so that a
        remote host's skew never reads as a stale heartbeat.
        """
        ...

    @abstractmethod
    async def is_alive(self, job_id: str, workdir: str) -> bool:
        """Whether this run will still start or is still going."""
        ...

    @abstractmethod
    async def terminate(
        self, job_id: str, workdir: str, *, force: bool = False
    ) -> bool:
        """Stop this run, `SIGKILL`-equivalent when `force`.

        Returns `False` when there was nothing left to terminate.
        """
        ...

    async def holds(
        self,
        job_id: str,  # noqa: ARG002 the default holds nothing
        workdir: str,  # noqa: ARG002 as above
    ) -> bool:
        """Whether the backend itself still has this job, control files aside.

        A lookup that fails raises `TransportError`, never `False`.
        """
        return False

    async def held(self, job_ids: Collection[str], workdir: str) -> set[str]:
        """Return those of `job_ids` that `holds` is true for."""
        return {job_id for job_id in job_ids if await self.holds(job_id, workdir)}

    async def stop_leftovers(
        self,
        job_id: str,  # noqa: ARG002 the default leaves a held job alone
        workdir: str,  # noqa: ARG002 as above
    ) -> bool:
        """Stop what a held job left behind once its own process is gone.

        Returns `False`, with nothing stopped, while that process lives. Raises
        `TransportError` when the stop cannot be confirmed.
        """
        return False

    async def observe(self, job_id: str, workdir: str) -> None:  # noqa: B027 deliberately concrete, see `start`
        """Keep what a later stop needs of a running job, before it can remove it.

        Called on every status read of a running job. A no-op by default.
        """

    async def confirm_stopped(self, job_id: str, workdir: str) -> None:  # noqa: B027 deliberately concrete, see `start`
        """Check, once the run's process is gone, that nothing it started lives on.

        Raises `TransportError` when that cannot be confirmed. A no-op by
        default, for a transport where the run's process is all there is.
        """

    @abstractmethod
    async def release(self, job_id: str, workdir: str) -> None:
        """Free whatever execution resource this run held once it has exited.

        A no-op for `ProcessTransport`. Idempotent. Raises `TransportError` when
        the resource cannot be confirmed gone.
        """
        ...

    @abstractmethod
    async def remove_tree(self, path: str) -> None:
        """Recursively remove `path`."""
        ...

    @abstractmethod
    async def probe(self) -> str | None:
        """Check the transport is reachable and healthy. Never raises.

        `None` when healthy, else the failing step's text.
        """
        ...

    async def usage(
        self,
        job_id: str,  # noqa: ARG002 the default reports nothing
        workdir: str,  # noqa: ARG002 as above
        *,
        final: bool = False,  # noqa: ARG002 as above
    ) -> list[UsageSample]:
        """Return this run's cumulative consumption.

        The result is `[]` for a transport that meters none. `final` marks the poll
        after the run ended, for transports whose figures settle late. Figures that
        cannot be read raise `TransportError`, never `[]`.
        """
        return []

    def vm_health(self) -> VmHealth | None:
        """Return the `VmHealth` a VM transport reports, `None` for one without VMs."""
        return None

    async def target_path(self, path: str) -> str:
        """`path`, a hub-side or `~`-rooted path, as the target's shell sees it.

        Identity by default, a mirroring transport maps it onto its mirror.
        """
        return path

    async def stage(self, job_id: str, workdir: str, spec: JobCreate) -> str | None:  # noqa: ARG002 deliberately concrete, see `start`
        """Put whatever this run needs on the target before its wrapper is written.

        Returns the commit of what was put there, None where `spec.git_sha` names it.
        A no-op by default.
        """
        return None

    async def start(self) -> None:  # noqa: B027 deliberately concrete, most transports need no startup
        """Prepare whatever this transport needs before it runs anything.

        A no-op by default, the microVM transport reattaches its VMs here.
        """

    async def stop(self) -> None:  # noqa: B027 deliberately concrete, see `start`
        """Release whatever `start` acquired, a no-op by default."""

    async def read_pid(self, job_id: str, workdir: str) -> int | None:
        """Read the pid the wrapper wrote for this run, `None` unless it holds one.

        A guest can write the file, and signalling group 0 or 1 would reach the
        caller's own group or every process, so only a pid above 1 counts.
        Built only from `file_size`/`read_range`. A transport whose runs never
        map onto a host pid (the microVM one) never calls it.
        """
        path = str(control.control_file(workdir, job_id, control.PID_FILE))
        # `file_size` goes first, as reading a FIFO over ssh would block.
        if await self.file_size(path) is None:
            return None
        data = await self.read_range(path, 0, 32)
        text = data.decode("utf-8", errors="replace").strip()
        if not re.fullmatch(r"[0-9]{1,9}", text) or int(text) <= 1:
            return None
        return int(text)
