"""`ShellBackend`, runner's whole orchestration, over a `Transport`.

Every method reconstructs its answer from the run's control directory (the
path contract in `control.py`) at call time, there is no in-memory job
record, no background loop, no cache. `build_backend` is the one place a
`RunnerConfig` becomes a live `Transport`.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from dataclasses import replace
from pathlib import PurePosixPath
from typing import TYPE_CHECKING
from weakref import WeakValueDictionary

from runner import _control as control
from runner._errors import (
    JobNotFoundError,
    LaunchError,
    LocalRunsDisabledError,
    TransportError,
    WorkdirBusyError,
)
from runner._models import HealthResponse, JobStatusResponse, TailResponse
from runner._runstate import Facts, Verdict, decide_state, resolve_reason
from runner._transports.process import ProcessTransport
from runner._wrapper import build_wrapper_script
from runner.calls import EnvStore, LocalExecutor, WorkdirLocks
from runner.plugin import (
    LOGGER_PACKAGE,
    SNAPSHOT_PACKAGE,
    STORAGE_PACKAGE,
    plugin_files,
)
from runner.sitetier import storage_prefix_path
from runner.snakemake_args import SnakemakeArgsError, merge, parse, render

if TYPE_CHECKING:
    from runner._config import RunnerConfig
    from runner._control import Stream
    from runner._local import LocalExec
    from runner._models import JobCreate, UsageSample
    from runner._transport import Transport
    from runner.calls import EnvRef, EnvSurface

logger = logging.getLogger(__name__)

# Cancel escalates SIGTERM -> SIGKILL after this many wall-clock seconds
# without the process group going quiet, overshooting by at most one poll
# interval and one liveness probe.
_CANCEL_TIMEOUT = 5.0
_POLL_INTERVAL = 0.5
_MAX_TAIL_LIMIT = 1 << 20  # 1 MiB


def _utf8_boundary(raw: bytes) -> bytes:
    """`raw` without a UTF-8 sequence its last three bytes leave unfinished.

    Never empties the chunk: a chunk with no boundary to back off to comes
    back unchanged and is decoded with replacement characters.
    """
    for back in range(1, min(3, len(raw)) + 1):
        # A byte's leading one bits: 0 for ASCII, 1 for a continuation byte,
        # else the length of the sequence it starts.
        ones = 8 - (0xFF ^ raw[-back]).bit_length()
        if ones == 0:
            return raw
        if ones == 1:
            continue
        return raw[:-back] if ones > back and len(raw) > back else raw
    return raw


def cut_chunk(raw: bytes, *, exited: bool, filled: bool, stream: Stream) -> bytes:
    """Return the part of a read chunk `tail` may emit.

    A running job's chunk ends at its last newline, because the events
    parser drops a partial line for good. A full console chunk without a
    newline is emitted anyway, since console text is only appended and a
    split line joins up again. A chunk that filled its limit and is not cut
    at a newline never ends inside a UTF-8 character; a short read is the
    end of the file and is kept as it is.
    """
    if exited:
        return _utf8_boundary(raw) if filled else raw
    newline_at = raw.rfind(b"\n")
    if newline_at != -1:
        return raw[: newline_at + 1]
    if stream == "console" and filled:
        return _utf8_boundary(raw)
    return b""


def _token_digest(token: str | None) -> str | None:
    """Return the store's digest of a run token, the form its row keeps."""
    return hashlib.sha256(token.encode()).hexdigest() if token else None


def _refuse_app_configfile(workdir: str, configfile: str | None) -> None:
    """Refuse a configfile under an app dir, which holds other runs' credentials."""
    if configfile is None:
        return
    path = PurePosixPath(workdir) / configfile
    # The workdir itself may sit below an app dir.
    if path.is_relative_to(workdir):
        path = path.relative_to(workdir)
    if control.APP_DIR in path.parts:
        msg = f"configfile must not be under {control.APP_DIR}: {configfile}"
        raise LaunchError(msg)


class ShellBackend:
    """Create, inspect and tear down runs over one `Transport`.

    Every call takes the run's `workdir` explicitly, never stored. The
    caller, the app, owns project/workdir bookkeeping, and is the only
    place that association lives.
    """

    def __init__(
        self,
        transport: Transport,
        config: RunnerConfig,
        envs: EnvSurface | None = None,
    ) -> None:
        self._transport = transport
        self._config = config
        self._envs = envs
        # One lock per job and its creates in flight, keyed by `(workdir, job_id)`.
        self._locks: WeakValueDictionary[tuple[str, str], asyncio.Lock] = (
            WeakValueDictionary()
        )
        self._creating: dict[tuple[str, str], set[asyncio.Task]] = {}

    def _lock(self, job_id: str, workdir: str) -> asyncio.Lock:
        return self._locks.setdefault((workdir, job_id), asyncio.Lock())

    async def ensure_env(self, workdir: str) -> EnvRef | None:
        """Return the shared env for `workdir`'s lock, `None` without a store."""
        if self._envs is None:
            return None
        return await self._envs.ensure_env(workdir)

    async def _read_text(self, path: str) -> str | None:
        """Read the whole of a small control file, or `None` if it is missing."""
        data = await self._transport.read_range(path, 0, _MAX_TAIL_LIMIT)
        if not data:
            return None
        return data.decode("utf-8", errors="replace")

    def _marker(self, workdir: str, job_id: str) -> str:
        """Return `run.sh`'s path, written last among `create`'s files.

        Its presence is this backend's proof that a job with this id exists.
        `create` keeps that proof honest: a launch that fails before its
        spawn removes the whole control dir.
        """
        return str(control.control_file(workdir, job_id, control.RUN_SCRIPT))

    async def create(
        self, job_id: str, spec: JobCreate
    ) -> tuple[JobStatusResponse, bool]:
        """Launch a new run, or hand back the existing one for the same id.

        Idempotent on `job_id`. A control directory that already exists is
        never touched again, so a retried request is safe. The answer carries the
        digest of the store token the job holds, not necessarily `spec`'s.

        All or nothing: once this returns or raises, the job's control dir
        either holds `run.sh` with a spawned run behind it, or does not
        exist. Every step from staging through the spawn is covered,
        cancellation included. A create that `cancel` or `delete` aborts
        raises `LaunchError`.
        """
        if self._config.local_runtime == "disabled":
            msg = "Local runs are disabled on this backend"
            raise LocalRunsDisabledError(msg)

        # A task of its own, so a stop can abort it without cancelling the caller.
        key = (spec.workdir_path, job_id)
        task = asyncio.create_task(self._create_locked(job_id, spec))
        tasks = self._creating.setdefault(key, set())
        tasks.add(task)

        def forget(done: asyncio.Task) -> None:
            tasks.discard(done)
            if not tasks:
                self._creating.pop(key, None)

        task.add_done_callback(forget)
        try:
            await asyncio.wait([task])
        except asyncio.CancelledError:
            await self._abort([task])
            raise
        if task.cancelled():
            msg = "The run was cancelled while it was being launched"
            raise LaunchError(msg)
        return task.result()

    async def _abort(self, tasks: list[asyncio.Task]) -> None:
        """Cancel creates in flight and wait for their cleanup."""
        for task in tasks:
            # A second cancel would cut short the cleanup the first one started.
            if not task.cancelling():
                task.cancel()
        if tasks:
            await asyncio.wait(tasks)

    async def _create_locked(
        self, job_id: str, spec: JobCreate
    ) -> tuple[JobStatusResponse, bool]:
        async with self._lock(job_id, spec.workdir_path):
            return await self._launch(job_id, spec)

    async def _launch(
        self, job_id: str, spec: JobCreate
    ) -> tuple[JobStatusResponse, bool]:
        workdir = spec.workdir_path
        marker = self._marker(workdir, job_id)
        if await self._transport.file_size(marker) is not None:
            status = await self._status(job_id, workdir)
            token = await self._read_text(
                str(control.control_file(workdir, job_id, control.STORE_TOKEN_FILE))
            )
            return status.model_copy(
                update={
                    "store_token_digest": _token_digest(token),
                    "vm_cpus": self._vm_cpus(),
                }
            ), False

        _refuse_app_configfile(workdir, spec.configfile)
        await self._check_no_live_siblings(job_id, workdir)

        control_dir = str(control.control_dir(workdir, job_id))
        spawning = launched = False
        try:
            staged = await self._transport.stage(job_id, workdir, spec)
            git_sha = staged or spec.git_sha

            env = await self.ensure_env(workdir)

            try:
                snakemake_args = render(
                    merge(
                        parse(self._config.default_snakemake_args),
                        parse(spec.snakemake_args),
                    )
                )
            except SnakemakeArgsError as exc:
                raise LaunchError(str(exc)) from exc

            packages = [
                (LOGGER_PACKAGE, control.PLUGIN_DIR),
                (STORAGE_PACKAGE, control.STORAGE_PLUGIN_DIR),
            ]
            if spec.site_store is not None:
                packages.append((SNAPSHOT_PACKAGE, control.SNAPSHOT_DIR))
            for package, subdir in packages:
                for relpath, text in plugin_files(package).items():
                    plugin_path = str(
                        control.control_file(workdir, job_id, f"{subdir}/{relpath}")
                    )
                    await self._transport.write_file(plugin_path, text)

            if spec.store_token is not None:
                await self._transport.write_file(
                    str(
                        control.control_file(workdir, job_id, control.STORE_TOKEN_FILE)
                    ),
                    spec.store_token,
                    private=True,
                )

            target = self._transport.target_path
            script = build_wrapper_script(
                pixi_path=await target(self._config.pixi_path),
                control_dir=await target(control_dir),
                configfile=spec.configfile,
                snakemake_args=snakemake_args,
                job_id=job_id,
                heartbeat_interval=self._config.heartbeat_interval,
                site_tier=(
                    await target(self._config.site_tier)
                    if self._config.site_tier is not None
                    else None
                ),
                env_manifest=env.manifest_path if env is not None else None,
                store_host=spec.store_host,
                site_store=spec.site_store,
            )
            await self._transport.write_file(marker, script, executable=True)

            spawning = True
            await self._transport.spawn_detached(
                marker,
                job_id=job_id,
                workdir=workdir,
                max_duration=spec.max_duration_seconds,
            )
            launched = True
        finally:
            if not launched:
                cleanup = asyncio.ensure_future(
                    self._cleanup_failed_launch(job_id, workdir, spawning=spawning)
                )
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError:
                    await asyncio.wait([cleanup])
                    raise

        return (
            JobStatusResponse(
                job_id=job_id,
                state="queued",
                git_sha=git_sha,
                store_token_digest=_token_digest(spec.store_token),
                vm_cpus=self._vm_cpus(),
            ),
            True,
        )

    def _vm_cpus(self) -> int | None:
        report = self._transport.vm_health()
        return report.vm_cpus if report else None

    async def _cleanup_failed_launch(
        self, job_id: str, workdir: str, *, spawning: bool
    ) -> None:
        """Undo a launch that never reached the end of its spawn.

        A spawn that was attempted may have started something, so a held job is
        killed and its stop confirmed first. A leftover `run.sh` would make a
        retried `create()` report `queued` forever with nothing launched, and a
        leftover store token would outlive the launch that needed it. A failure
        here is logged and swallowed, so the launch's own error is the one the
        caller sees.
        """
        if spawning:
            try:
                try:
                    # `confirm_stopped` alone does not end every transport's job.
                    if await self._transport.holds(job_id, workdir):
                        await self._transport.terminate(job_id, workdir, force=True)
                finally:
                    await self._transport.confirm_stopped(job_id, workdir)
            except Exception:
                logger.warning(
                    "Job %s: could not confirm the stop of a failed launch",
                    job_id,
                    exc_info=True,
                )
        try:
            await self._transport.remove_tree(str(control.control_dir(workdir, job_id)))
        except Exception:
            logger.warning(
                "Job %s: could not remove the control dir of a failed launch",
                job_id,
                exc_info=True,
            )

    async def _check_no_live_siblings(self, job_id: str, workdir: str) -> None:
        """Refuse a new run while another job's run is `running` or `queued` here.

        Only job directories that have a `run.sh` count, one whose launch never got
        that far is not a run.
        """
        busy = "Another run is still active in this project"
        exited = []
        runs_root = str(PurePosixPath(workdir) / control.APP_DIR / control.RUNS_DIR)
        for sibling_id in await self._transport.list_dir(runs_root):
            if sibling_id == job_id:
                continue
            sibling_marker = self._marker(workdir, sibling_id)
            if await self._transport.file_size(sibling_marker) is None:
                continue
            verdict = await self._decide(sibling_id, workdir)
            if verdict.state != "exited":
                raise WorkdirBusyError(busy)
            exited.append(sibling_id)
        if await self._still_held(exited, workdir):
            raise WorkdirBusyError(busy)

    async def _settle(self, job_id: str, workdir: str) -> Verdict:
        """Return the run's state, `running` for a job the transport still holds."""
        verdict = await self._decide(job_id, workdir)
        # The guest can write the files read for it. A wrapper on its way out is
        # held for a moment too, and the next read finds it gone.
        if verdict.state == "exited" and await self._still_held([job_id], workdir):
            return Verdict("running")
        if verdict.state == "running":
            await self._transport.observe(job_id, workdir)
        return verdict

    async def _decide(self, job_id: str, workdir: str) -> Verdict:
        """Probe the run's control files until they decide its state.

        Frees the run's resource on a terminal verdict, the one chance to.
        """

        def ctl(name: str) -> str:
            return str(control.control_file(workdir, job_id, name))

        facts = Facts()
        while isinstance(need := decide_state(facts), str):
            match need:
                case "exit":
                    exit_text = await self._read_text(ctl(control.EXIT_FILE))
                    facts = replace(facts, exit_text=exit_text)
                case "cancelled":
                    size = await self._transport.file_size(ctl(control.CANCELLED_FILE))
                    facts = replace(facts, cancelled=size is not None)
                case "heartbeat":
                    age = await self._transport.age(ctl(control.HEARTBEAT_FILE))
                    facts = replace(facts, heartbeat_age=age)
                case "alive":
                    alive = await self._transport.is_alive(job_id, workdir)
                    facts = replace(facts, alive=alive)
                case "exit_after":
                    exit_text = await self._read_text(ctl(control.EXIT_FILE))
                    facts = replace(facts, exit_after_text=exit_text)
        verdict = need
        if verdict.unreadable_exit:
            logger.warning(
                "Job %s: unreadable %s control file", job_id, control.EXIT_FILE
            )
        if verdict.state == "exited":
            await self._transport.release(job_id, workdir)
        return verdict

    async def _still_held(self, job_ids: list[str], workdir: str) -> bool:
        """Whether the transport holds any of these exited jobs.

        What a dead controller left behind is stopped first and does not count.
        """
        held = await self._transport.held(job_ids, workdir)
        stopped = [await self._stop_leftovers(job_id, workdir) for job_id in held]
        return not all(stopped)

    async def _stop_leftovers(self, job_id: str, workdir: str) -> bool:
        """Whether all a held job still had were leftovers, now stopped."""
        try:
            return await self._transport.stop_leftovers(job_id, workdir)
        except TransportError:
            logger.warning(
                "Job %s: could not stop what it left behind", job_id, exc_info=True
            )
            return False

    async def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        """Return this run's current state, derived fresh from its control directory.

        `JobNotFoundError` says the run script is missing, not that the job has
        stopped, as a run can delete its own. `cancel` is what proves a stop.

        A launch in flight that already wrote the run script is waited out, since
        one its caller abandoned is undone and leaves no job.
        """
        # A copy, as a create that ends meanwhile leaves the live set.
        creating = list(self._creating.get((workdir, job_id), ()))
        marker = self._marker(workdir, job_id)
        if creating and await self._transport.file_size(marker) is not None:
            await asyncio.wait(creating)
        return await self._status(job_id, workdir)

    async def _status(self, job_id: str, workdir: str) -> JobStatusResponse:
        """`status` for a caller that may hold the job's lock, so it never waits."""
        if await self._transport.file_size(self._marker(workdir, job_id)) is None:
            raise JobNotFoundError(job_id)

        verdict = await self._settle(job_id, workdir)
        reason_text: str | None = None
        if verdict.state == "exited":
            reason_text = await self._read_text(
                str(control.control_file(workdir, job_id, control.REASON_FILE))
            )

        return JobStatusResponse(
            job_id=job_id,
            state=verdict.state,
            exit_code=verdict.exit_code,
            reason=resolve_reason(verdict, reason_text),
        )

    async def tail(
        self, job_id: str, workdir: str, stream: Stream, offset: int, limit: int
    ) -> TailResponse:
        """One chunk of `stream`, cut by `cut_chunk`.

        On events, a running job's line longer than `limit` is read whole, so
        the response may carry more than `limit` bytes, up to 1 MiB.
        """
        capped_limit = max(0, min(limit, _MAX_TAIL_LIMIT))
        current = await self.status(job_id, workdir)
        exited = current.state == "exited"

        path = str(control.control_file(workdir, job_id, control.STREAM_FILES[stream]))
        raw = await self._transport.read_range(path, offset, capped_limit)
        filled = capped_limit > 0 and len(raw) >= capped_limit
        if (
            not exited
            and stream == "events"
            and filled
            and b"\n" not in raw
            and capped_limit < _MAX_TAIL_LIMIT
        ):
            raw = await self._transport.read_range(path, offset, _MAX_TAIL_LIMIT)
            filled = len(raw) >= _MAX_TAIL_LIMIT

        kept = cut_chunk(raw, exited=exited, filled=filled, stream=stream)

        return TailResponse(
            stream=stream,
            offset=offset,
            next_offset=offset + len(kept),
            data=kept.decode("utf-8", errors="replace"),
            exited=exited,
        )

    async def _remove_storage_prefix(self, job_id: str) -> None:
        """Best-effort removal of this run's per-job cache storage prefix.

        The wrapper removes `<site_tier>/storage/<job_id>` itself once
        snakemake exits on its own, but a cancelled or force-killed run never
        reaches that line, leaking the directory forever. `cancel` and
        `delete` call this instead, idempotent and best-effort. A failure
        here must never fail the caller's cancel or delete.
        """
        if self._config.site_tier is None:
            return
        path = storage_prefix_path(self._config.site_tier, job_id)
        try:
            await self._transport.remove_tree(path)
        except Exception:
            logger.warning(
                "Failed to remove storage prefix for job %s", job_id, exc_info=True
            )

    async def usage(
        self, job_id: str, workdir: str, *, final: bool = False
    ) -> list[UsageSample]:
        """Return what this run has consumed so far, as its transport meters it."""
        return await self._transport.usage(job_id, workdir, final=final)

    async def cancel(self, job_id: str, workdir: str) -> JobStatusResponse:
        """Terminate the run, escalating to a forced kill if needed.

        A job the transport holds, or one with a run script whose state is not
        `exited`, is signalled. Every cancel then confirms the transport's stop,
        since the control files are the guest's to write. `JobNotFoundError`
        means there is no run script and the transport holds nothing. A create
        in flight for the id is aborted first.

        Wall-clock time, not a poll count, bounds the soft phase, so a slow
        transport reaches the forced kill within `_CANCEL_TIMEOUT` plus at
        most one poll interval and one liveness probe.
        """
        await self._abort(list(self._creating.get((workdir, job_id), ())))
        async with self._lock(job_id, workdir):
            return await self._cancel(job_id, workdir)

    async def _cancel(self, job_id: str, workdir: str) -> JobStatusResponse:
        held = await self._transport.holds(job_id, workdir)
        marker = self._marker(workdir, job_id)
        missing = await self._transport.file_size(marker) is None
        current = await self._readable_status(job_id, workdir)
        # Nothing is signalled that is neither held nor a run seen unfinished,
        # the pid file may name a reused pid.
        stop = held or (not missing and (current is None or current.state != "exited"))

        if stop:
            await self._terminate(job_id, workdir)
        await self._transport.confirm_stopped(job_id, workdir)
        if stop and not missing:
            await self._mark_cancelled(job_id, workdir)
        await self._remove_storage_prefix(job_id)

        if missing and not held:
            raise JobNotFoundError(job_id)
        if stop:
            current = None if missing else await self._readable_status(job_id, workdir)
        if current is None or current.state != "exited":
            return JobStatusResponse(job_id=job_id, state="exited")
        return current

    async def _readable_status(
        self, job_id: str, workdir: str
    ) -> JobStatusResponse | None:
        """Return the run's status, None when it cannot be told."""
        try:
            return await self._status(job_id, workdir)
        except JobNotFoundError:
            return None
        except Exception:
            logger.warning("Job %s: could not read the status", job_id, exc_info=True)
            return None

    async def _terminate(self, job_id: str, workdir: str) -> None:
        deadline = time.monotonic() + _CANCEL_TIMEOUT
        signalled = await self._transport.terminate(job_id, workdir)
        alive = True
        while time.monotonic() < deadline:
            await asyncio.sleep(_POLL_INTERVAL)
            if not signalled:
                # A wrapper spawned just before the cancel writes its pid late.
                signalled = await self._transport.terminate(job_id, workdir)
            alive = await self._transport.is_alive(job_id, workdir)
            if not alive:
                break
        if alive:
            await self._transport.terminate(job_id, workdir, force=True)

    async def _mark_cancelled(self, job_id: str, workdir: str) -> None:
        """Write the marker that reads `exited`, so a heartbeat cannot revive it."""
        try:
            # `private` replaces a symlink the guest put there, never follows it.
            await self._transport.write_file(
                str(control.control_file(workdir, job_id, control.CANCELLED_FILE)),
                "",
                private=True,
            )
        except Exception:
            logger.warning(
                "Job %s: could not write the %s control file",
                job_id,
                control.CANCELLED_FILE,
                exc_info=True,
            )

    async def delete(self, job_id: str, workdir: str) -> None:
        """Cancel, then remove the control directory.

        Nothing else in `workdir` is ever touched.

        A stop that cannot be confirmed keeps the control directory and the
        scheduler names it records for a retry. With nothing to stop, the
        leftovers go and `JobNotFoundError` is raised.
        """
        await self._abort(list(self._creating.get((workdir, job_id), ())))
        control_dir = str(control.control_dir(workdir, job_id))
        async with self._lock(job_id, workdir):
            try:
                await self._cancel(job_id, workdir)
            except JobNotFoundError:
                await self._transport.release(job_id, workdir)
                await self._transport.remove_tree(control_dir)
                raise
            await self._transport.release(job_id, workdir)
            await self._remove_storage_prefix(job_id)
            await self._transport.remove_tree(control_dir)

    async def start(self) -> None:
        """Delegate to the transport's own startup (a no-op for `ProcessTransport`)."""
        await self._transport.start()

    async def stop(self) -> None:
        """Delegate to the transport's own teardown (a no-op for `ProcessTransport`)."""
        await self._transport.stop()

    async def health(self) -> HealthResponse:
        """Return this backend's transport reachability plus its configured runtime."""
        detail = await self._transport.probe()
        transport_ok = detail is None
        report = self._transport.vm_health()
        return HealthResponse(
            status="ok" if transport_ok else "degraded",
            transport=transport_ok,
            runtime=self._config.local_runtime,
            detail=detail,
            image_digest=report.image_digest if report else None,
            kvm_available=report.kvm_available if report else None,
            vm_cpus=report.vm_cpus if report else None,
            call_cpus=report.call_cpus if report else None,
            vm_memory_mib=report.vm_memory_mib if report else None,
            max_vms=report.max_vms if report else None,
            host_memory_mib=report.host_memory_mib if report else None,
            view_roots=report.view_roots if report else None,
        )


def build_backend(
    config: RunnerConfig,
    envs: EnvSurface | None = None,
    *,
    local: LocalExec | None = None,
) -> ShellBackend:
    """Build the `ShellBackend` for an in-process `config.local_runtime`.

    `slurm` and `microvm` runs need a caller-built transport, the exec host
    assembles the microvm one. Under `unsafe-process` a missing `envs`
    becomes an `EnvStore` over `config.pixi` when that is set. With `local`,
    runs use its transport and a missing `envs` is its surface's.
    """
    if config.local_runtime in ("slurm", "microvm"):
        msg = f"{config.local_runtime} runs need a caller-built transport"
        raise LaunchError(msg)
    if local is not None:
        return ShellBackend(
            local.transport(config.launch_timeout),
            config,
            envs if envs is not None else local.surface().envs,
        )
    if envs is None and config.local_runtime == "unsafe-process":
        envs = _process_envs(config)
    return ShellBackend(ProcessTransport(config.launch_timeout), config, envs)


def _process_envs(config: RunnerConfig) -> EnvSurface | None:
    if config.pixi is None:
        return None
    return EnvStore(
        config.pixi,
        LocalExecutor(config.pixi_path, WorkdirLocks()),
        config.pixi_path,
        config.install_timeout,
    )
