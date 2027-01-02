"""`SlurmSshTransport`: a slurm-ssh login node as a runner `Transport`.

A path under a project's `.pypsa-app` on this computer maps onto the project's
mirror, `<remote_root>/<project id>`. The
`SiteTransfer` moves the files, every other verb is one ssh command.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import os
import posixpath
import re
import shlex
import time
import uuid
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

import yaml

from runner import _control as control
from runner._errors import TransportError
from runner._transfer import Site
from runner._transport import (
    PS_COMMAND,
    CommandResult,
    Transport,
    finish_spawn,
    run_groups,
)
from runner._transports.sacct import SACCT_FIELDS, parse_sacct
from runner._transports.site_sweep import parse_report as parse_sweep_report
from runner._transports.site_sweep import (
    plan_text,
    sweep_command,
)
from runner._transports.ssh import DEFAULT_RUN_TIMEOUT, PROBE_TIMEOUT
from runner.plugin.pypsa_app_snapshot import NOT_THERE, open_parent, open_regular

if TYPE_CHECKING:
    from collections.abc import Collection

    from runner._models import JobCreate, UsageSample
    from runner._transfer import DeliveryAnswer, SiteTransfer
    from runner._transports.site_sweep import SweepReport
    from runner._transports.ssh import SshSession

__all__ = [
    "REASON_PROFILE_INVALID",
    "REASON_PROFILE_MISSING",
    "SYSTEM_PROFILE_ROOT",
    "ProfileError",
    "ProfileResources",
    "SlurmSshTransport",
    "parse_profile_resources",
]

logger = logging.getLogger(__name__)

# `terminate`'s readback: rounds of `squeue` + `scancel`, seconds apart.
_CANCEL_READBACKS = 10
_CANCEL_READBACK_INTERVAL = 1
_SQUEUE_FAILED_EXIT = 3
# A soft terminate's one queue read, well inside ShellBackend's 5 s soft budget;
# a timed-out read fails like any other and leaves the stop to the KILL.
_SOFT_SQUEUE_TIMEOUT = 2
_CANCEL_UNCONFIRMED_EXIT = 4
# `holds`' one queue read, past which the run counts as held.
_HOLDS_SQUEUE_TIMEOUT = 10.0
# The Slurm executor names a run's allocations after its run id, a uuid.
_JOB_NAME = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_JOB_NAMES_LIMIT = 1 << 16
# Names kept per run. A stop's script carries them twice and Linux caps one
# argument at 128 KiB, past which not even the signal would be sent.
_KEPT_NAMES_MAX = 1000

REASON_PROFILE_MISSING = (
    "Snakemake profile {name!r} not found on {host}: create"
    " ~/.config/snakemake/{name}/config.yaml under the cluster account,"
    " for example:\n"
    "executor: slurm\n"
    "jobs: 50\n"
    "default-resources:\n"
    "  - slurm_partition=<partition>\n"
    "  - slurm_account=<account>"
)
REASON_PROFILE_INVALID = (
    "Snakemake profile {name!r} on {host} is not a valid YAML mapping: fix its"
    " config.v8+.yaml or config.yaml"
)

# Where Snakemake looks after the user's config dir; tests point it elsewhere.
SYSTEM_PROFILE_ROOT = "/etc/xdg/snakemake"
# Snakemake >= 8 reads the v8+ file in preference to `config.yaml`.
_PROFILE_FILES = ("config.v8+.yaml", "config.yaml")
_PROFILE_MISSING_EXIT = 3

# `timeout` exits 124 on expiry. 137 is any SIGKILL, an OOM kill included.
_TIMEOUT_EXIT = 124
_SSH_MARGIN = 60.0
_FAILURE_TAIL = 2000
_SWEEP_PLAN = ".cache/sweep-plan"
_SINFO_TIMEOUT = 15.0
# How long a job's `sacct` answer is reused.
SACCT_INTERVAL = 120.0
# How far back `sacct` looks for a run that removed its launch marker, 90 days.
_USAGE_LOOKBACK = 90 * 24 * 3600

_RESOURCE_KEYS = {"slurm_partition": "partition", "slurm_account": "account"}
_BARE_WORD = re.compile(r"[A-Za-z0-9_.-]+")
_QUOTED = re.compile(r"""(['"])(.*)\1""", re.DOTALL)


class ProfileError(RuntimeError):
    """A missing or unparsable Snakemake profile, `str(exc)` is the prose."""


@dataclass(frozen=True)
class ProfileResources:
    """The Slurm partition and account a profile's `default-resources` name."""

    partition: str | None
    account: str | None


def _literal(value: object) -> str | None:
    """Return `value` when it is a bare word or a quoted literal, else None."""
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    text = str(value).strip()
    quoted = _QUOTED.fullmatch(text)
    if quoted:
        text = quoted.group(2)
        return text or None
    return text if _BARE_WORD.fullmatch(text) else None


def parse_profile_resources(text: str) -> ProfileResources:
    """Partition and account from a profile's YAML, `ProfileError` if not a mapping."""
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        msg = "not valid YAML"
        raise ProfileError(msg) from exc
    if not isinstance(doc, dict):
        msg = "not a YAML mapping"
        raise ProfileError(msg)
    raw = doc.get("default-resources", doc.get("default_resources"))
    pairs: dict[str, object] = {}
    if isinstance(raw, dict):
        pairs = {str(k): v for k, v in raw.items()}
    elif isinstance(raw, list):
        for item in raw:
            if isinstance(item, str) and "=" in item:
                key, _, value = item.partition("=")
                pairs[key.strip()] = value
    found: dict[str, str | None] = {"partition": None, "account": None}
    for key, field in _RESOURCE_KEYS.items():
        if key in pairs:
            found[field] = _literal(pairs[key])
    return ProfileResources(partition=found["partition"], account=found["account"])


def _project_id(name: str) -> str:
    """Return `name` if it is a project id in its canonical form, else raise."""
    try:
        canonical = str(uuid.UUID(name))
    except ValueError:
        canonical = None
    if name != canonical:
        msg = f"not a project id: {name!r}"
        raise TransportError(msg)
    return name


def _names_path(job_id: str) -> str:
    return str(control.control_file(".", job_id, control.SLURM_RUNS_FILE))


def _kept_names(workdir: str, job_id: str) -> set[str]:
    """Return the allocation names kept on this computer."""
    try:
        with (
            open_parent(Path(workdir), _names_path(job_id)) as (folder, name),
            open_regular(name, dir_fd=folder) as file,
        ):
            return set(filter(_JOB_NAME.fullmatch, file.read().decode().split()))
    except OSError as exc:
        if exc.errno not in NOT_THERE:
            raise
        return set()


def _keep_names(workdir: str, job_id: str, names: list[str]) -> None:
    """Add `names` to those kept, logging a failure, as the cluster still has them."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW
    try:
        with open_parent(Path(workdir), _names_path(job_id), create=True) as (
            folder,
            name,
        ):
            fd = os.open(name, flags, 0o600, dir_fd=folder)
            with os.fdopen(fd, "w") as file:
                file.writelines(f"{entry}\n" for entry in names)
    except OSError:
        logger.warning(
            "Job %s: could not keep its Slurm job names", job_id, exc_info=True
        )


def _drop_names(control_dir: str) -> None:
    """Remove the names kept for the run of `control_dir`, and its folder if empty."""
    split = control.split_app_path(control_dir)
    if split is None:
        return
    workdir, rel = split
    with contextlib.suppress(OSError):
        with open_parent(Path(workdir), f"{rel}/{control.SLURM_RUNS_FILE}") as (
            folder,
            name,
        ):
            os.unlink(name, dir_fd=folder)
        with open_parent(Path(workdir), rel) as (runs, name):
            os.rmdir(name, dir_fd=runs)


class SlurmSshTransport(Transport):
    """Runs, files and signals on one slurm login node, over one `SshSession`."""

    def __init__(
        self,
        session: SshSession,
        *,
        remote_root: str,
        profile: str,
        launch_timeout: float = 10.0,
        transfer: SiteTransfer,
        project: str | None,
    ) -> None:
        self._session = session
        self._project = project
        self._transfer = transfer
        self._configured_root = remote_root
        self._profile = profile
        self._launch_timeout = launch_timeout
        # The login node's $HOME, fetched once for every ~-rooted path.
        self._home: str | None = None
        self._usage_memo: dict[str, tuple[float, list[UsageSample]]] = {}
        # Groups `terminate` signalled, by `(job_id, workdir)`, until a stop is
        # confirmed. The signal ends the script they were found by first.
        self._signalled: dict[tuple[str, str], list[int]] = {}

    @property
    def session(self) -> SshSession:
        """The ssh session every command of this transport runs over."""
        return self._session

    async def resolve_home(self) -> str:
        """Return the login node's `$HOME`, fetched once."""
        if self._home is None:
            result = await self._session.run('printf %s "$HOME"', check=False)
            home = result.stdout.strip() if result.exit_status == 0 else ""
            if not home:
                msg = (
                    "could not resolve the home directory on "
                    f"{self._session.target.host}"
                )
                raise TransportError(msg)
            self._home = home
        return self._home

    async def remote_root(self) -> str:
        """Return the configured `remote_root`, its `~` resolved on the login node."""
        if not self._configured_root.startswith("~"):
            return self._configured_root
        return f"{await self.resolve_home()}{self._configured_root[1:]}"

    async def mirror(self) -> str:
        """Return the mirror of this transport's project on the login node."""
        if self._project is None:
            msg = "this transport has no project, so it has no mirror"
            raise TransportError(msg)
        return await self.mirror_of(self._project)

    async def mirror_of(self, project: str) -> str:
        """Return the mirror of the project with the id `project`."""
        name = _project_id(project)
        return f"{await self.remote_root()}/{name}"

    async def _remote(self, path: str) -> str:
        """`path` on the login node: `~` resolved, a hub path under the mirror."""
        if path.startswith("~"):
            mapped = f"{await self.resolve_home()}{path[1:]}"
        else:
            split = control.split_app_path(path)
            mapped = path if split is None else f"{await self.mirror()}/{split[1]}"
        root = await self.remote_root()
        if (
            ".." in PurePosixPath(mapped).parts
            or not posixpath.isabs(mapped)
            or control.contained_path(root, mapped) is None
        ):
            msg = "path outside the remote root"
            raise TransportError(msg)
        return mapped

    async def target_path(self, path: str) -> str:
        return await self._remote(path)

    async def run(
        self,
        cmd: str,
        *,
        cwd: str | None = None,
        timeout: float | None = None,  # noqa: ASYNC109 passed through to the session
    ) -> CommandResult:
        if cwd is not None:
            cmd = f"cd {shlex.quote(await self.mirror())} && {cmd}"
        return await self._session.run(
            cmd,
            check=False,
            timeout=DEFAULT_RUN_TIMEOUT if timeout is None else timeout,
        )

    async def spawn_detached(
        self,
        script: str,
        *,
        job_id: str,  # noqa: ARG002 the script path and pid file identify it
        workdir: str,  # noqa: ARG002 the mirror is the project's
        max_duration: float | None = None,  # noqa: ARG002 slurm enforces its own limits
    ) -> None:
        mirror = await self.mirror()
        remote_script = await self._remote(script)
        await finish_spawn(
            self._session.run(
                f"cd {shlex.quote(mirror)} && setsid -f bash "
                f"{shlex.quote(remote_script)} </dev/null >/dev/null 2>&1"
            )
        )

    async def write_file(
        self,
        path: str,
        content: str,
        *,
        executable: bool = False,
        private: bool = False,
    ) -> None:
        target = await self._remote(path)
        remote = shlex.quote(target)
        parent = shlex.quote(posixpath.dirname(target))
        if private:
            command = (
                f"mkdir -p {parent} && rm -f {remote} && (umask 077; cat > {remote})"
            )
        else:
            command = f"mkdir -p {parent} && cat > {remote}"
        if executable:
            command += f" && chmod 755 {remote}"
        await self._session.run(command, stdin=content.encode())

    async def read_range(self, path: str, offset: int, limit: int) -> bytes:
        return await self._session.read_range(await self._remote(path), offset, limit)

    async def file_size(self, path: str) -> int | None:
        return await self._session.file_size(await self._remote(path))

    async def list_dir(self, path: str) -> list[str]:
        result = await self._session.run(
            f"find {shlex.quote(await self._remote(path))} -mindepth 1 -maxdepth 1 "
            "-printf '%f\\n' 2>/dev/null",
            check=False,
        )
        if result.exit_status != 0:
            return []
        return [line for line in result.stdout.splitlines() if line]

    async def age(self, path: str) -> float | None:
        return await self.remote_age(await self._remote(path))

    async def remote_age(self, remote: str) -> float | None:
        """`age` of a path already on the login node, never mapped as a hub path."""
        result = await self._session.run(
            f"stat -c %Y {shlex.quote(remote)} 2>/dev/null && date +%s",
            check=False,
        )
        if result.exit_status != 0:
            return None
        modified, now = result.stdout.split()
        return float(int(now) - int(modified))

    async def holds(self, job_id: str, workdir: str) -> bool:
        """Whether the run has a process or an allocation left.

        A queue that cannot be read counts as held, so a cancel still signals the
        processes and a run does not read as exited meanwhile.
        """
        return bool(await self.held([job_id], workdir))

    async def held(self, job_ids: Collection[str], workdir: str) -> set[str]:
        """Answer `holds` for many runs with one process listing and one queue read."""
        if not job_ids:
            return set()
        listing = await self._processes()
        held = {
            job_id
            for job_id in job_ids
            if await self._groups(job_id, workdir, listing=listing)
        }
        names = {
            job_id: await self._job_names(job_id, workdir)
            for job_id in job_ids
            if job_id not in held
        }
        named = {job_id for job_id, recorded in names.items() if recorded}
        if not named:
            return held
        try:
            result = await self._session.run(
                f"squeue --user={self._user()} --noheader --format='%i %T %j'",
                timeout=_HOLDS_SQUEUE_TIMEOUT,
            )
        except TransportError:
            logger.warning(
                "Jobs %s: could not read the queue",
                ", ".join(sorted(named)),
                exc_info=True,
            )
            return held | named
        rows = [line.split(None, 2) for line in result.stdout.splitlines()]
        queued = {
            row[2]
            for row in rows
            if len(row) == 3 and row[1] != "COMPLETING"  # noqa: PLR2004 id, state, name
        }
        return held | {job_id for job_id in named if queued.intersection(names[job_id])}

    async def stop_leftovers(self, job_id: str, workdir: str) -> bool:
        """Cancel the allocations of a run whose controller is gone."""
        if await self._groups(job_id, workdir):
            return False
        await self.confirm_stopped(job_id, workdir)
        return True

    async def observe(self, job_id: str, workdir: str) -> None:
        await self._job_names(job_id, workdir)

    async def _job_names(self, job_id: str, workdir: str) -> list[str]:
        """Return the names of the run's allocations.

        The run records them in its control dir, which it can also remove. Each name
        read there is kept in the run's folder on this computer, out of its reach.
        """
        path = str(control.control_file(workdir, job_id, control.SLURM_RUNS_FILE))
        remote = shlex.quote(await self._remote(path))
        result = await self._session.run(
            f"[ -f {remote} ] && head -c {_JOB_NAMES_LIMIT} {remote}", check=False
        )
        kept = await asyncio.to_thread(_kept_names, workdir, job_id)
        found = dict.fromkeys(filter(_JOB_NAME.fullmatch, result.stdout.splitlines()))
        new = [name for name in found if name not in kept]
        room = max(0, _KEPT_NAMES_MAX - len(kept))
        if len(new) > room:
            logger.warning(
                "Job %s: recorded over %d Slurm job names, the rest are ignored",
                job_id,
                _KEPT_NAMES_MAX,
            )
            new = new[:room]
        if new:
            await asyncio.to_thread(_keep_names, workdir, job_id, new)
        return sorted(kept.union(new))

    async def is_alive(self, job_id: str, workdir: str) -> bool:
        if await self._groups(job_id, workdir):
            return True
        pid = await self.read_pid(job_id, workdir)
        if pid is not None:
            command = f"kill -0 -- -{pid} 2>/dev/null"
        else:
            marker = shlex.quote(
                await self._remote(
                    str(control.control_file(workdir, job_id, control.RUN_SCRIPT))
                )
            )
            command = (
                f"m=$(stat -c %Y {marker} 2>/dev/null) || exit 1; "
                f"[ $(( $(date +%s) - m )) -lt {math.ceil(self._launch_timeout)} ]"
            )
        result = await self._session.run(command, check=False)
        return result.exit_status == 0

    async def _processes(self) -> str:
        """Return the login node's `PS_COMMAND` output."""
        result = await self._session.run(PS_COMMAND, check=False)
        if result.exit_status != 0:
            msg = f"cannot list processes: {result.stderr.strip()}"
            raise TransportError(msg)
        return result.stdout

    async def _groups(
        self, job_id: str, workdir: str, *, listing: str | None = None
    ) -> list[int]:
        """Find the run's live process groups without its files.

        `listing` is a `_processes` answer to look in, a fresh one by default.
        """
        script = await self._remote(
            str(control.control_file(workdir, job_id, control.RUN_SCRIPT))
        )
        if listing is None:
            listing = await self._processes()
        signalled = self._signalled.get((job_id, workdir), ())
        return run_groups(listing, script, signalled)

    async def terminate(
        self, job_id: str, workdir: str, *, force: bool = False
    ) -> bool:
        """Signal the run's group, then cancel its allocations until none is left.

        The group, found by its run script and else by the pid file, is
        signalled first so it stops submitting. Then a readback
        loop keeps cancelling the allocations named in the run's recorded job
        names until a `squeue` read finds none, so a submission still in flight
        at the first read is cancelled too. A later run in the same mirror
        records its own names and outlives this cancel. A forced call also
        waits for the group to be gone. A soft one reads once while the group
        lives, leaving that wait to the caller's liveness polling.

        Raises `TransportError` when `squeue` fails, after a name-scoped
        `scancel` of the recorded names (a soft call whose group still lives
        leaves both to the forced one, as it does a read slower than
        `_SOFT_SQUEUE_TIMEOUT`), or when allocations, or for a forced call the
        group, outlive the readback rounds: the cancel cannot be confirmed
        then.
        """
        return await self._readback(
            job_id, workdir, signal_name="KILL" if force else "TERM"
        )

    async def confirm_stopped(self, job_id: str, workdir: str) -> None:
        """Cancel the allocations a gone group left behind, until none is left.

        A soft `terminate`'s one read may predate a submission still in
        flight, so once the group is gone the queue is read back again. A group
        that lives on raises `TransportError`.
        """
        await self._readback(job_id, workdir, signal_name=None)
        self._signalled.pop((job_id, workdir), None)

    async def _readback(
        self, job_id: str, workdir: str, *, signal_name: str | None
    ) -> bool:
        """`terminate`'s script, signalling the group with `signal_name` first."""
        # The guest can write the pid file, so the processes are asked first.
        groups = await self._groups(job_id, workdir)
        if signal_name and groups:
            self._signalled[job_id, workdir] = groups
        elif signal_name:
            pid = await self.read_pid(job_id, workdir)
            groups = [] if pid is None else [pid]
        names = await self._job_names(job_id, workdir)
        user = self._user()
        soft = signal_name == "TERM"
        signal = "".join(
            f"kill -{signal_name} -- -{group} 2>/dev/null && hit=0; "
            for group in groups
            if signal_name
        )
        # Every call but the soft one waits out the group. That one runs inside the
        # backend's cancel budget, so it reads once while the group lives and
        # leaves the wait to its `is_alive` polls and the forced readback; a
        # failed read must not keep that caller from escalating to the KILL.
        group_gone = "" if soft else '[ -z "$live" ] && '
        soft_stop = '[ -n "$live" ] && break; ' if soft else ""
        bound = f"timeout {_SOFT_SQUEUE_TIMEOUT} " if soft else ""
        # A sent KILL does not prove the group gone: a member in D state outlives it.
        group_outlived = (
            ""
            if soft
            else '[ -n "$live" ] && { echo process group $g is still running; '
            f"exit {_CANCEL_UNCONFIRMED_EXIT}; }}; "
        )
        result = await self._session.run(
            f"g='{' '.join(map(str, groups))}'; hit=1; "
            f"{signal}"
            # Only the allocations this run named: a later run in the same mirror
            # shares its WorkDir and must outlive a retried stop of this one.
            f"n='{' '.join(names)}'; i=0; "
            "while :; do "
            # A zombie leader still holds its group id, so only live members count.
            'live=$([ -n "$g" ] && ps -A -o pgid= -o stat= | '
            'awk -v g="$g" \'BEGIN { split(g, w, " "); for (j in w) want[w[j]] } '
            "($1 in want) && $2 !~ /^Z/'); "
            f"out=$({bound}squeue --user={user} --noheader --format='%i %T %j') "
            # Unread, the queue still gets the base's name-scoped cancel request.
            f"|| {{ {soft_stop}"
            f'[ -n "$n" ] && scancel --user={user} --name={",".join(names)}; '
            f"exit {_SQUEUE_FAILED_EXIT}; }}; "
            # The whole name, which may hold spaces, must equal a recorded one;
            # neither the id nor the state ever does. A COMPLETING allocation
            # is already cancelled and only winding down.
            "ids=$(printf '%s\\n' \"$out\" | "
            'awk -v n="$n" \'BEGIN { k = split(n, w, " "); '
            "for (j = 1; j <= k; j++) want[w[j]] } "
            '{ name = $0; sub(/^[^ ]+ [^ ]+ /, "", name) } '
            '(name in want) && $2 != "COMPLETING" {print $1}\'); '
            f'[ -z "$ids" ] && {group_gone}break; '
            '[ -n "$ids" ] && { hit=0; scancel $ids; }; '
            f"{soft_stop}"
            "i=$((i+1)); "
            f'if [ "$i" -ge {_CANCEL_READBACKS} ]; then '
            # A soft call gets here only once its group is gone.
            '[ -n "$ids" ] && '
            f"{{ echo Slurm allocations survived the cancel: $ids; "
            f"exit {_CANCEL_UNCONFIRMED_EXIT}; }}; "
            f"{group_outlived}"
            "break; fi; "
            f"sleep {_CANCEL_READBACK_INTERVAL}; "
            "done; "
            'exit "$hit"',
            check=False,
            timeout=DEFAULT_RUN_TIMEOUT + _CANCEL_READBACKS * _CANCEL_READBACK_INTERVAL,
        )
        if result.exit_status == _SQUEUE_FAILED_EXIT:
            msg = f"squeue failed, cannot confirm the cancel: {result.stderr.strip()}"
            raise TransportError(msg)
        if result.exit_status == _CANCEL_UNCONFIRMED_EXIT:
            msg = f"cannot confirm the cancel: {' '.join(result.stdout.split())}"
            raise TransportError(msg)
        return result.exit_status == 0

    async def usage(
        self, job_id: str, workdir: str, *, final: bool = False
    ) -> list[UsageSample]:
        """Return the run's allocations from `sacct`, by the job names it recorded.

        A failed `sacct` raises `TransportError`, so it never reads as no usage.
        """
        memo = self._usage_memo.get(job_id)
        now = time.monotonic()
        if not final and memo is not None and now - memo[0] < SACCT_INTERVAL:
            return memo[1]
        names = await self._job_names(job_id, workdir)
        if not names:
            return []
        mirror = await self.mirror()
        marker = await self._remote(
            str(control.control_file(workdir, job_id, control.RUN_SCRIPT))
        )
        user = self._user()
        # The names are unique to the run, the start only bounds the search.
        result = await self._session.run(
            f"readlink -f {shlex.quote(mirror)}; "
            f"m=$(stat -c %Y {shlex.quote(marker)} 2>/dev/null) "
            f"|| m=$(($(date +%s) - {_USAGE_LOOKBACK})); "
            f"sacct --user={user} --name={','.join(names)} "
            "--starttime=$(date -d @$m +%Y-%m-%dT%H:%M:%S 2>/dev/null "
            "|| date -r $m +%Y-%m-%dT%H:%M:%S) "
            f"-X -n -P -o {SACCT_FIELDS}",
            check=False,
        )
        if result.exit_status != 0:
            msg = f"sacct failed for job {job_id}: {result.stderr.strip()}"
            raise TransportError(msg)
        resolved, _, text = result.stdout.partition("\n")
        samples = parse_sacct(text, resolved.strip())
        self._usage_memo[job_id] = (now, samples)
        return samples

    def _user(self) -> str:
        """Return the Slurm user as a shell word.

        It is the login's own when the target has none.
        """
        spec_user = self._session.target.user
        return '"$USER"' if spec_user is None else shlex.quote(spec_user)

    async def release(self, job_id: str, workdir: str) -> None:
        """Do nothing: a login-node run holds nothing to release."""

    async def remove_tree(self, path: str) -> None:
        await self._session.run(f"rm -rf {shlex.quote(await self._remote(path))}")
        await asyncio.to_thread(_drop_names, path)

    async def probe(self) -> str | None:
        for command, timeout in (("true", PROBE_TIMEOUT), ("sinfo", _SINFO_TIMEOUT)):
            try:
                result = await self._session.run(command, timeout=timeout, check=False)
            except TransportError as exc:
                logger.warning(
                    "%s probe failed for slurm backend %s",
                    command,
                    self._session.target.name,
                    exc_info=True,
                )
                return str(exc)
            if result.exit_status != 0:
                return result.stderr.strip() or f"{command} failed"
        return None

    async def stage(self, job_id: str, workdir: str, spec: JobCreate) -> str | None:
        """Make the mirror and control dirs, then send what the transfer sends."""
        mirror = await self.mirror()
        rctl = await self._remote(str(control.control_dir(workdir, job_id)))
        await self._session.run(f"mkdir -p {shlex.quote(mirror)} {shlex.quote(rctl)}")
        return await self._transfer.send(await self._site(), job_id, spec)

    async def deliver_results(self, job_id: str, workdir: str) -> DeliveryAnswer:
        """Bring the run's results back from the cluster, as the transfer does it."""
        return await self._transfer.collect(await self._site(), job_id, workdir)

    async def _site(self) -> Site:
        return Site(
            session=self._session,
            mirror=await self.mirror(),
            remote_root=await self.remote_root(),
        )

    async def sweep(
        self,
        protect_mirrors: Collection[str],
        keep_envs: Collection[str] | None,
        budget: float,
        *,
        cap_bytes: int | None = None,
        idle_days: int = 14,
        now: int | None = None,
    ) -> SweepReport:
        """Evict idle tier objects, mirrors and envs on the login node within `budget`.

        `now` is the sweep's start clock, read by the caller before it listed the live
        projects; the current time when None.

        `protect_mirrors` are the `mirror_of()` paths of projects with a live run.
        `keep_envs` are the lock hashes no env may be dropped for, None keeps every
        env. A failure is raised.
        """
        root = await self.remote_root()
        plan = f"{root}/{_SWEEP_PLAN}"
        await self.write_file(
            plan,
            plan_text(
                sorted(protect_mirrors),
                None if keep_envs is None else sorted(keep_envs),
            ),
        )
        result = await self._session.run(
            sweep_command(
                root,
                plan,
                budget=budget,
                cap_bytes=cap_bytes,
                idle_days=idle_days,
                now=int(time.time()) if now is None else now,
            ),
            check=False,
            timeout=budget + _SSH_MARGIN,
        )
        report = parse_sweep_report(result.stdout)
        if result.exit_status not in {0, _TIMEOUT_EXIT}:
            msg = (
                f"the site sweep exited {result.exit_status}: "
                f"{result.stderr.strip()[-_FAILURE_TAIL:]}"
            )
            raise TransportError(msg)
        return report

    @property
    def shares_storage(self) -> bool:
        return False

    async def workdir_relative(
        self,
        workdir: str,  # noqa: ARG002 the mirror is the project's
        path: str,
    ) -> str | None:
        """`path` relative to the mirror, also via a symlink-resolved prefix."""
        mirror = await self.mirror()
        resolved = control.contained_path(mirror, path)
        if resolved is not None:
            return posixpath.relpath(resolved, posixpath.normpath(mirror))
        if not posixpath.isabs(path) or ".." in PurePosixPath(path).parts:
            return None
        segment = PurePosixPath(mirror).name
        parts = PurePosixPath(path).parts
        for index, part in enumerate(parts):
            if part == segment and index + 1 < len(parts):
                return PurePosixPath(*parts[index + 1 :]).as_posix()
        return None

    async def read_workdir_tail(
        self,
        workdir: str,  # noqa: ARG002 the mirror is the project's
        path: str,
        limit: int,
    ) -> str | None:
        """Read the last `limit` bytes of a regular file under the project's mirror."""
        resolved = control.contained_path(await self.mirror(), path)
        if resolved is None:
            return None
        size = await self._session.file_size(resolved)
        if size is None:
            return None
        raw = await self._session.read_range(resolved, max(0, size - limit), limit)
        return raw.decode("utf-8", errors="replace")

    async def resolve_profile(self) -> ProfileResources:
        """Find the Snakemake profile on the login node and read its resources."""
        name = shlex.quote(self._profile)
        files = " ".join(shlex.quote(f) for f in _PROFILE_FILES)
        result = await self._session.run(
            'for d in "${XDG_CONFIG_HOME:-$HOME/.config}"/snakemake/'
            f"{name} {shlex.quote(SYSTEM_PROFILE_ROOT)}/{name}; do "
            f'for f in {files}; do if [ -f "$d/$f" ]; then '
            'cat "$d/$f"; exit 0; fi; done; '
            "done; exit 3",
            check=False,
        )
        host = self._session.target.host
        if result.exit_status == _PROFILE_MISSING_EXIT:
            raise ProfileError(
                REASON_PROFILE_MISSING.format(name=self._profile, host=host)
            )
        if result.exit_status != 0:
            msg = result.stderr.strip() or "slurm profile probe failed"
            raise TransportError(msg)
        try:
            return parse_profile_resources(result.stdout)
        except ProfileError as exc:
            raise ProfileError(
                REASON_PROFILE_INVALID.format(name=self._profile, host=host)
            ) from exc
