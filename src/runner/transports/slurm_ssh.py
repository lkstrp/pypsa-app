"""`SlurmSshTransport`: a slurm-ssh login node as a runner `Transport`.

Hub-side paths map onto the workdir's mirror, `<remote_root>/<basename>-<digest>`.
`stage` pushes with rsync, every other verb is one ssh command.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import posixpath
import re
import shlex
import shutil
import tempfile
import time
from dataclasses import dataclass
from functools import partial
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Literal, NoReturn

import yaml

from runner import control
from runner.contentstore import is_digest
from runner.errors import TransportError
from runner.plugin.pypsa_app_snapshot.rules import matches_any
from runner.plugin.pypsa_app_snapshot.walk import tier_object
from runner.transport import CommandResult, Transport
from runner.transports.sacct import SACCT_FIELDS, parse_sacct
from runner.transports.site_sweep import parse_report as parse_sweep_report
from runner.transports.site_sweep import (
    plan_text,
    sweep_command,
)
from runner.transports.ssh import DEFAULT_RUN_TIMEOUT, PROBE_TIMEOUT

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Sequence

    from runner.models import JobCreate, UsageSample
    from runner.transports.site_sweep import SweepReport
    from runner.transports.ssh import SshSession

__all__ = [
    "REASON_PROFILE_INVALID",
    "REASON_PROFILE_MISSING",
    "SYSTEM_PROFILE_ROOT",
    "ProfileError",
    "ProfileResources",
    "PullPlan",
    "SlurmSshTransport",
    "parse_profile_resources",
    "pull_plan",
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

_PUSH_TIMEOUT = 3600.0
# Propose walks the tree, then deliver is capped at 900 seconds by the script.
_DELIVER_TIMEOUT = 3600.0
# rsync's exit when some listed files could not be transferred.
_RSYNC_PARTIAL = 23
# `timeout` exits 124 on expiry. 137 is any SIGKILL, an OOM kill included.
_TIMEOUT_EXIT = 124
_SSH_MARGIN = 60.0
_FAILURE_TAIL = 2000
_SWEEP_PLAN = ".cache/sweep-plan"
_SINFO_TIMEOUT = 15.0
# How long a job's `sacct` answer is reused.
SACCT_INTERVAL = 120.0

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


ProposalState = Literal["delivered", "pending", "none"]


@dataclass(frozen=True)
class PulledProposal:
    """A cluster proposal whose new blobs are in the hub tier, ready to commit.

    `site_held` maps the hash of each blob left on the cluster to its size.
    """

    document: dict[str, Any]
    site_held: dict[str, int]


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


_PROPOSAL = "the cluster's proposal.json"


def _require_digests(digests: Iterable[str], source: str) -> None:
    """Raise `TransportError` unless every entry is a well-formed digest."""
    if not all(is_digest(d) for d in digests):
        msg = f"{source} names a malformed hash"
        raise TransportError(msg)


@dataclass(frozen=True)
class PullPlan:
    """What a pull moves: `pull` the hashes the hub fetches, `site_held` the rest.

    `site_held` maps the hash of each blob left on the cluster to its size.
    """

    pull: frozenset[str]
    site_held: dict[str, int]


def _refuse(what: str) -> NoReturn:
    """Raise the `TransportError` of a malformed proposal, naming only `what`."""
    msg = f"{_PROPOSAL} is malformed: {what}"
    raise TransportError(msg)


def _entries(document: dict[str, Any], key: str) -> list[dict[str, Any]]:
    """Return the `key` list of the proposal, refused unless it is a list of objects."""
    entries = document.get(key)
    if not isinstance(entries, list):
        _refuse(f"`{key}` is not a list")
    if not all(isinstance(entry, dict) for entry in entries):
        _refuse(f"an entry of `{key}` is not an object")
    return entries


def _require_shape(document: Any) -> None:
    """Refuse a proposal the pull rules cannot read, never echoing its contents."""
    if not isinstance(document, dict):
        _refuse("not a JSON object")
    for row in _entries(document, "files"):
        for field in ("hash", "path"):
            if not isinstance(row.get(field), str):
                _refuse(f"a file row lacks a string `{field}`")
    for blob in _entries(document, "blobs"):
        if not isinstance(blob.get("hash"), str):
            _refuse("a blob lacks a string `hash`")
        if "size" not in blob:
            _refuse("a blob lacks its `size`")
    bundle = document.get("bundle_hash")
    if bundle and not isinstance(bundle, str):
        _refuse("`bundle_hash` is not a string")


def pull_plan(document: Any, roots: Sequence[str]) -> PullPlan:
    """Plan the pull of a cluster proposal, `TransportError` when it is malformed.

    `roots` are the cluster-owned roots: a file row under one stays on the cluster.
    """
    _require_shape(document)
    stripped = [r.strip("/") for r in roots]
    # Every required hash, not only the proposal's blobs: site.propose omits
    # a hash the base already holds, which a non-retrieved row may still need.
    pull = {
        row["hash"]
        for row in document["files"]
        if not matches_any(row["path"], stripped)
    }
    if document.get("bundle_hash"):
        pull.add(document["bundle_hash"])
    blobs = {b["hash"]: b["size"] for b in document["blobs"]}
    files = {row["hash"] for row in document["files"]}
    _require_digests(pull | blobs.keys() | files, _PROPOSAL)
    # Every retrieved row, not only the new ones: the hub never pulls them.
    if any("size" not in row for row in document["files"] if row["hash"] not in pull):
        _refuse("a cluster-held file row lacks its `size`")
    held = {
        row["hash"]: row["size"] for row in document["files"] if row["hash"] not in pull
    }
    return PullPlan(pull=frozenset(pull), site_held=held)


def _object_list(hub_tier: Path, digests: Iterable[str], *, push: bool) -> Path | None:
    """Build a `--files-from` list of the objects to move, None when there are none.

    A push lists only what the hub tier holds, a pull only what it lacks. Creates
    `hub_tier` for a pull.
    """
    wanted = sorted(d for d in digests if tier_object(hub_tier, d).is_file() == push)
    if not wanted:
        return None
    hub_tier.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", prefix="pypsa-app-objects-", delete=False
    ) as handle:
        handle.write("".join(f"objects/{d[:2]}/{d}\n" for d in wanted))
    return Path(handle.name)


def _install_verified(staging: Path, hub_tier: Path, digests: Iterable[str]) -> None:
    """Move each staged object whose bytes hash to its digest into the hub tier.

    A symlink or a mismatch is dropped, an object the hub tier holds is kept.
    """
    for digest in digests:
        staged = tier_object(staging, digest)
        if staged.is_symlink() or not staged.is_file():
            continue
        target = tier_object(hub_tier, digest)
        if target.is_file() and not target.is_symlink():
            continue
        h = hashlib.sha256()
        with staged.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                h.update(chunk)
        if h.hexdigest() != digest:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        staged.replace(target)


def _missing_objects(hub_tier: Path, digests: Iterable[str]) -> list[str]:
    """Return the digests the hub tier holds no regular file for."""
    return sorted(
        d
        for d in digests
        if tier_object(hub_tier, d).is_symlink()
        or not tier_object(hub_tier, d).is_file()
    )


class SlurmSshTransport(Transport):
    """Runs, files and signals on one slurm login node, over one `SshSession`."""

    def __init__(  # noqa: PLR0913 every knob is a distinct deployment setting
        self,
        session: SshSession,
        *,
        remote_root: str,
        profile: str,
        launch_timeout: float = 10.0,
        roots: Callable[[str], tuple[str, ...]] | None = None,
        hub_tier: Path | None = None,
        site_tier: str | None = None,
        current_rows: Callable[[str], bytes | None] | None = None,
    ) -> None:
        self._session = session
        # The ssh courier's two tiers and the hub's current snapshot rows.
        self._hub_tier = hub_tier
        self._site_tier = site_tier
        self._current_rows = current_rows
        self._configured_root = remote_root
        self._profile = profile
        self._launch_timeout = launch_timeout
        self._roots = roots
        # The login node's $HOME, fetched once for every ~-rooted path.
        self._home: str | None = None
        self._usage_memo: dict[str, tuple[float, list[UsageSample]]] = {}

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

    async def mirror(self, workdir: str) -> str:
        """Return the mirrored copy of `workdir` on the login node."""
        workdir = str(PurePosixPath(workdir))
        digest = hashlib.sha256(workdir.encode()).hexdigest()[:8]
        return f"{await self.remote_root()}/{PurePosixPath(workdir).name}-{digest}"

    async def _remote(self, path: str) -> str:
        """`path` on the login node: `~` resolved, a hub path under its mirror."""
        if path.startswith("~"):
            mapped = f"{await self.resolve_home()}{path[1:]}"
        else:
            split = control.split_app_path(path)
            if split is None:
                mapped = path
            else:
                workdir, rel = split
                mapped = f"{await self.mirror(workdir)}/{rel}"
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
            cmd = f"cd {shlex.quote(await self.mirror(cwd))} && {cmd}"
        return await self._session.run(
            cmd,
            check=False,
            timeout=DEFAULT_RUN_TIMEOUT if timeout is None else timeout,
        )

    async def spawn_detached(
        self,
        script: str,
        *,
        job_id: str,  # noqa: ARG002 the pid file is this transport's handle
        workdir: str,
        max_duration: float | None = None,  # noqa: ARG002 slurm enforces its own limits
    ) -> None:
        mirror = await self.mirror(workdir)
        remote_script = await self._remote(script)
        await self._session.run(
            f"cd {shlex.quote(mirror)} && setsid -f bash "
            f"{shlex.quote(remote_script)} </dev/null >/dev/null 2>&1"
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

    async def is_alive(self, job_id: str, workdir: str) -> bool:
        ctl = await self._remote(str(control.control_dir(workdir, job_id)))
        pid = shlex.quote(f"{ctl}/{control.PID_FILE}")
        marker = shlex.quote(f"{ctl}/{control.RUN_SCRIPT}")
        result = await self._session.run(
            f"if [ -s {pid} ]; then kill -0 -- -$(cat {pid}) 2>/dev/null; "
            f"else m=$(stat -c %Y {marker} 2>/dev/null) || exit 1; "
            f"[ $(( $(date +%s) - m )) -lt {math.ceil(self._launch_timeout)} ]; fi",
            check=False,
        )
        return result.exit_status == 0

    async def terminate(
        self, job_id: str, workdir: str, *, force: bool = False
    ) -> bool:
        """Signal the run's group, then cancel its allocations until none is left.

        The group is signalled first so it stops submitting. Then a readback
        loop keeps cancelling the allocations named in the run's recorded job
        names until a `squeue` read finds none, so a submission still in flight
        at the first read is cancelled too. A later run in the same mirror
        records its own names and outlives this cancel. A forced call also
        waits for the group to be gone; a soft one reads once while the group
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
        flight, so once the group is gone the queue is read back again.
        """
        await self._readback(job_id, workdir, signal_name=None)

    async def _readback(
        self, job_id: str, workdir: str, *, signal_name: str | None
    ) -> bool:
        """`terminate`'s script, signalling the group with `signal_name` first."""
        pid_path = await self._remote(
            str(control.control_file(workdir, job_id, control.PID_FILE))
        )
        runs = await self._slurm_runs(workdir, job_id)
        user = self._user()
        force = signal_name == "KILL"
        signal = (
            f'[ -n "$pid" ] && kill -{signal_name} -- -"$pid" 2>/dev/null && hit=0; '
            if signal_name
            else ""
        )
        # Only the forced call waits out the group. A soft one runs inside the
        # backend's cancel budget, so it reads once while the group lives and
        # leaves the wait to its `is_alive` polls and the forced readback; a
        # failed read must not keep that caller from escalating to the KILL.
        group_gone = '[ -z "$live" ] && ' if force else ""
        soft_stop = '[ -n "$live" ] && break; ' if signal_name == "TERM" else ""
        bound = f"timeout {_SOFT_SQUEUE_TIMEOUT} " if signal_name == "TERM" else ""
        # A sent KILL does not prove the group gone: a member in D state outlives it.
        group_outlived = (
            '[ -n "$live" ] && { echo process group "$pid" outlived the KILL; '
            f"exit {_CANCEL_UNCONFIRMED_EXIT}; }}; "
            if force
            else ""
        )
        result = await self._session.run(
            f"pid=$(cat {shlex.quote(pid_path)} 2>/dev/null); hit=1; "
            f"{signal}"
            # Only the allocations this run named: a later run in the same mirror
            # shares its WorkDir and must outlive a retried stop of this one.
            f"n=\" $(sort -u {runs} 2>/dev/null | tr '\\n' ' ')\"; i=0; "
            "while :; do "
            # A zombie leader still holds its group id, so only live members count.
            'live=$([ -n "$pid" ] && ps -A -o pgid= -o stat= | '
            "awk -v g=\"$pid\" '$1==g && $2 !~ /^Z/'); "
            f"out=$({bound}squeue --user={user} --noheader --format='%i %T %j') "
            # Unread, the queue still gets the base's name-scoped cancel request.
            f"|| {{ {soft_stop}c=$(sort -u {runs} 2>/dev/null | paste -sd, -); "
            f'[ -n "$c" ] && scancel --user={user} --name="$c"; '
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
        mirror = await self.mirror(workdir)
        marker = await self._remote(
            str(control.control_file(workdir, job_id, control.RUN_SCRIPT))
        )
        runs = await self._slurm_runs(workdir, job_id)
        user = self._user()
        # No launch marker or no recorded name means no jobs of this run.
        result = await self._session.run(
            f"readlink -f {shlex.quote(mirror)}; "
            f"m=$(stat -c %Y {shlex.quote(marker)} 2>/dev/null) || exit 0; "
            f"n=$(sort -u {runs} 2>/dev/null | paste -sd, -); "
            '[ -n "$n" ] || exit 0; '
            f'sacct --user={user} --name="$n" '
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

    async def _slurm_runs(self, workdir: str, job_id: str) -> str:
        """Return the quoted remote path of the run's recorded Slurm job names."""
        path = control.control_file(workdir, job_id, control.SLURM_RUNS_FILE)
        return shlex.quote(await self._remote(str(path)))

    async def release(self, job_id: str, workdir: str) -> None:
        """Do nothing: a login-node run holds nothing to release."""

    async def remove_tree(self, path: str) -> None:
        await self._session.run(f"rm -rf {shlex.quote(await self._remote(path))}")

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

    async def stage(self, job_id: str, workdir: str, spec: JobCreate) -> None:
        """Make the mirror and control dirs, then push objects for an ssh courier."""
        mirror = await self.mirror(workdir)
        rctl = await self._remote(str(control.control_dir(workdir, job_id)))
        await self._session.run(f"mkdir -p {shlex.quote(mirror)} {shlex.quote(rctl)}")
        if spec.site_store is not None and spec.site_store.courier == "ssh":
            # A bucket courier has the cluster materialise the project itself.
            await self._push_objects(workdir, rctl)

    def _courier_tiers(self) -> tuple[Path, str, Callable[[str], bytes | None]]:
        if (
            self._hub_tier is None
            or self._site_tier is None
            or self._current_rows is None
        ):
            msg = "the ssh courier needs hub_tier, site_tier and current_rows"
            raise TransportError(msg)
        return self._hub_tier, self._site_tier, self._current_rows

    async def _push_objects(self, workdir: str, rctl: str) -> None:
        """Write the rows file and push the hub-held objects the cluster lacks."""
        hub_tier, site_tier, current_rows = self._courier_tiers()
        rows = await asyncio.to_thread(current_rows, workdir)
        if rows is None:
            return
        await self._session.run(
            f"mkdir -p {shlex.quote(site_tier)} && cat > "
            f"{shlex.quote(f'{rctl}/{control.SNAPSHOT_ROWS_FILE}')}",
            stdin=rows,
        )
        snapshot = json.loads(rows)
        digests = {row["hash"] for row in snapshot["files"]}
        if snapshot.get("bundle_hash"):
            digests.add(snapshot["bundle_hash"])
        _require_digests(digests, "the snapshot rows")
        await self._rsync_objects(hub_tier, digests, push=True)

    async def _rsync_objects(
        self,
        hub_tier: Path,
        digests: Iterable[str],
        *,
        push: bool,
        check: bool = True,
    ) -> CommandResult:
        """Move `digests` between the tiers, skipping present ones.

        A push sends only what the hub tier holds. A pull names every digest, and a
        missing one fails the transfer.
        """
        site_tier = self._courier_tiers()[1]
        login = self._session.target.login
        listing = await asyncio.to_thread(
            partial(_object_list, hub_tier, digests, push=push)
        )
        if listing is None:
            return CommandResult(exit_status=0, stdout="", stderr="")
        staging = None
        try:
            hub = f"{hub_tier}/"
            site = f"{login}:{site_tier}/"
            if push:
                return await self._session.rsync(
                    [
                        "-a",
                        "--ignore-existing",
                        "--chmod=Fa-w",
                        f"--files-from={listing}",
                        hub,
                        site,
                    ],
                    timeout=_PUSH_TIMEOUT,
                    check=check,
                )
            staging = await asyncio.to_thread(
                tempfile.mkdtemp, prefix=".pypsa-app-staging-", dir=hub_tier.parent
            )
            try:
                return await self._session.rsync(
                    [
                        "-a",
                        "--no-links",
                        "--chmod=Fa-w",
                        f"--files-from={listing}",
                        site,
                        f"{staging}/",
                    ],
                    timeout=_PUSH_TIMEOUT,
                    check=check,
                )
            finally:
                await asyncio.to_thread(
                    _install_verified, Path(staging), hub_tier, digests
                )
        finally:
            await asyncio.to_thread(listing.unlink, missing_ok=True)
            if staging is not None:
                await asyncio.to_thread(shutil.rmtree, staging, ignore_errors=True)

    async def deliver_proposal(
        self, job_id: str, workdir: str
    ) -> ProposalState | PulledProposal:
        """Report where the run's proposal stands, delivering a script's once.

        With `proposal.sh`, run it: `none` when it is absent, `delivered` when
        `delivered.json` exists, `pending` while only `proposal.json` does. Without
        a script, an ssh run's `proposal.json` is read and its blobs pulled.
        """
        rctl = await self._remote(str(control.control_dir(workdir, job_id)))
        script = shlex.quote(f"{rctl}/{control.PROPOSAL_SCRIPT}")
        delivered = shlex.quote(f"{rctl}/{control.DELIVERED_FILE}")
        proposal = shlex.quote(f"{rctl}/{control.PROPOSAL_FILE}")
        state = await self._session.run(
            f"if [ -e {script} ]; then "
            f"if [ -e {delivered} ]; then echo delivered; else echo run; fi; "
            f"elif [ -e {delivered} ]; then echo delivered; "
            f"elif [ -e {proposal} ]; then echo read; else echo none; fi",
            check=False,
            timeout=DEFAULT_RUN_TIMEOUT,
        )
        answer = state.stdout.strip()
        if answer in ("none", "delivered"):
            return answer  # type: ignore[return-value]
        if answer == "read":
            return await self._pull_proposal(workdir, proposal)
        await self._session.run(f"bash {script}", check=False, timeout=_DELIVER_TIMEOUT)
        landed = await self._session.run(
            f"[ -e {delivered} ]", check=False, timeout=DEFAULT_RUN_TIMEOUT
        )
        return "delivered" if landed.exit_status == 0 else "pending"

    async def _pull_proposal(self, workdir: str, proposal: str) -> PulledProposal:
        hub_tier = self._courier_tiers()[0]
        read = await self._session.run(f"cat {proposal}", timeout=DEFAULT_RUN_TIMEOUT)
        try:
            document = json.loads(read.stdout)
        except ValueError as exc:
            msg = "the cluster's proposal.json is not valid JSON"
            raise TransportError(msg) from exc
        plan = pull_plan(document, await self._retrieved_roots(workdir))
        await self._rsync_objects(hub_tier, plan.pull, push=False)
        unverified = await asyncio.to_thread(_missing_objects, hub_tier, plan.pull)
        if unverified:
            msg = f"the cluster's objects do not hash to their digests: {unverified}"
            raise TransportError(msg)
        return PulledProposal(document=document, site_held=plan.site_held)

    async def mark_delivered(
        self, job_id: str, workdir: str, document: dict[str, Any]
    ) -> None:
        """Record that the hub committed the proposal: `delivered.json`, no proposal."""
        rctl = await self._remote(str(control.control_dir(workdir, job_id)))
        delivered = shlex.quote(f"{rctl}/{control.DELIVERED_FILE}")
        proposal = shlex.quote(f"{rctl}/{control.PROPOSAL_FILE}")
        await self._session.run(
            f"cat > {delivered} && rm -f {proposal}",
            stdin=json.dumps(document).encode(),
        )

    async def fetch_object(self, digest: str) -> bool:
        """Fetch one object from the cluster tier into the hub tier.

        False when the cluster lacks it, `TransportError` when it is unreachable.
        """
        _require_digests([digest], "the requested object")
        hub_tier = self._courier_tiers()[0]
        result = await self._rsync_objects(hub_tier, [digest], push=False, check=False)
        if not await asyncio.to_thread(_missing_objects, hub_tier, [digest]):
            return True
        if result.exit_status == 0:
            return False
        if result.exit_status == _RSYNC_PARTIAL and not await self._site_has(digest):
            return False
        msg = f"fetching {digest} failed: {result.stderr.strip()}"
        raise TransportError(msg)

    async def _site_has(self, digest: str) -> bool:
        """Whether the cluster tier holds the object: a failed copy is not absence."""
        site = shlex.quote(f"{self._courier_tiers()[1]}/objects/{digest[:2]}/{digest}")
        found = await self._session.run(
            f"test -f {site}", check=False, timeout=DEFAULT_RUN_TIMEOUT
        )
        return found.exit_status == 0

    async def _retrieved_roots(self, workdir: str) -> tuple[str, ...]:
        """Return the cluster-owned roots, from `roots`."""
        if self._roots is None:
            return ()
        return await asyncio.to_thread(self._roots, workdir)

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
        workdirs; the current time when None.

        `protect_mirrors` are the `mirror()` paths of workdirs with a live run.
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

    async def workdir_relative(self, workdir: str, path: str) -> str | None:
        """`path` relative to the mirror, also via a symlink-resolved prefix."""
        mirror = await self.mirror(workdir)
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
        self, workdir: str, path: str, limit: int
    ) -> str | None:
        """Read the last `limit` bytes of a regular file under the workdir's mirror."""
        resolved = control.contained_path(await self.mirror(workdir), path)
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
