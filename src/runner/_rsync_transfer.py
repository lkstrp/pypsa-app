"""`RsyncTransfer`: sends a project folder to a cluster and fetches a run's changes."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import posixpath
import secrets
import shutil
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from runner import _control as control
from runner._errors import (
    ConnectionLost,
    DeliveryHeld,
    DeliveryLost,
    FolderSendError,
    LaunchError,
    TransportError,
)
from runner._folder import (
    Item,
    MirrorState,
    RemoteItem,
    Rules,
    Sent,
    changed_by_run,
    cleared_by_run,
    cleared_markers,
    content_of,
    scan,
    to_delete,
    to_send,
)
from runner._mirror import (
    has_root,
    list_mirror,
    make_folders,
    mtime_ns,
    physical_paths,
    present_files,
    pull,
    push,
    remove_paths,
)
from runner._models import FolderSend
from runner.plugin.pypsa_app_snapshot import (
    NOT_THERE,
    hash_open,
    link_destination,
    open_parent,
    open_regular,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable

    from runner._models import JobCreate
    from runner._transfer import Site

__all__ = ["Fetched", "RsyncTransfer", "retire", "was_sent"]

logger = logging.getLogger(__name__)

_ROUNDS = 3

_SENT = "sent.json"
_FETCHED = "fetched.json"
_INCOMING = "incoming"

_UNREACHABLE = "the cluster could not be reached"
_NO_STORAGE = "the cluster's storage could not be reached"
_NOT_FETCHED = "the run's files could not be fetched"


@dataclass(frozen=True)
class Fetched:
    """What a run changed, its files waiting in `staging`.

    `outside` counts links the transfer did not fetch because they leave the project.
    `cleared` lists what to remove for the markers the run cleared, in that order.
    """

    items: dict[str, Item]
    staging: Path
    sent: Sent
    outside: int
    cleared: list[str]


def _run_path(job_id: str, name: str) -> str:
    """Return the project path of `name` in the folder of the run `job_id`."""
    control.validate_job_id(job_id)
    return f"{control.control_dir('.', job_id)}/{name}"


def was_sent(workdir: Path, job_id: str) -> bool:
    """Whether a send of the run `job_id` is recorded in `workdir`."""
    return _read_json(workdir, _run_path(job_id, _SENT)) is not None


def retire(workdir: Path, job_id: str) -> None:
    """Remove the record of the send, that of the fetch and the staging dir."""
    try:
        with open_parent(workdir, _run_path(job_id, _SENT)) as (folder, _):
            for name in (_SENT, _FETCHED):
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(name, dir_fd=folder)
            with contextlib.suppress(FileNotFoundError):
                # GNU rsync copies a folder's mode, and a read-only one keeps its files.
                for *_, staged in os.fwalk(_INCOMING, dir_fd=folder):
                    os.fchmod(staged, 0o700)
                shutil.rmtree(_INCOMING, dir_fd=folder)
        # The folder may hold more than the transfer put there.
        with (
            open_parent(workdir, _run_path(job_id, "")) as (runs, name),
            contextlib.suppress(OSError),
        ):
            os.rmdir(name, dir_fd=runs)
    except OSError as exc:
        if exc.errno not in NOT_THERE:
            raise


def _write_json(workdir: Path, path: str, data: Any) -> None:
    """Replace `workdir/path` with `data`, following no link and keeping `workdir`."""
    tmp = f".tmp-{secrets.token_hex(8)}"
    with open_parent(workdir, path, create=True) as (folder, name):
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=folder)
        try:
            with os.fdopen(fd, "w") as file:
                json.dump(data, file)
            os.replace(tmp, name, src_dir_fd=folder, dst_dir_fd=folder)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(tmp, dir_fd=folder)


def _read_json(workdir: Path, path: str) -> Any:
    """Return the content of `workdir/path`, None when it is absent or unreadable."""
    try:
        with (
            open_parent(workdir, path) as (folder, name),
            open_regular(name, dir_fd=folder) as file,
        ):
            return json.load(file)
    except ValueError:
        return None
    except OSError as exc:
        if exc.errno not in NOT_THERE:
            raise
        return None


def _mirror_state_path(site: Site) -> str:
    # With the host, as two clusters may have the same root.
    place = f"{site.session.target.login}:{site.remote_root}"
    digest = hashlib.sha256(place.encode()).hexdigest()[:8]
    return f".pypsa-app/state/mirror-{digest}.json"


def _load_mirror_state(workdir: Path, site: Site) -> MirrorState:
    saved = _read_json(workdir, _mirror_state_path(site)) or {}
    return {
        path: (value, mode, RemoteItem(**entry))
        for path, (value, mode, entry) in saved.items()
    }


def _state_of(items: dict[str, Item], remote: dict[str, RemoteItem]) -> MirrorState:
    return {
        path: (*content_of(item), remote[path])
        for path, item in items.items()
        if path in remote
    }


def _save_mirror_state(workdir: Path, site: Site, state: MirrorState) -> None:
    data = {p: (value, mode, asdict(e)) for p, (value, mode, e) in state.items()}
    _write_json(workdir, _mirror_state_path(site), data)


def _as_configured(target: str, physical: dict[str, str]) -> str:
    """Return `target` below the configured paths where it names a physical one."""
    for real, place in physical.items():
        if target.startswith(f"{real}/"):
            return place + target.removeprefix(real)
    return target


def _link_text(site: Site, path: str, target: str) -> str:
    """Return `target` as a relative text where it points into the mirror."""
    mirror = posixpath.normpath(site.mirror)
    if not target.startswith(f"{mirror}/"):
        return target
    folder = posixpath.join(mirror, posixpath.dirname(path))
    return posixpath.relpath(target, folder)


def _in_store(site: Site, path: str, target: str) -> bool:
    """Whether the link at `path` points into the cluster's object store."""
    resolved = posixpath.normpath(
        posixpath.join(site.mirror, posixpath.dirname(path), target)
    )
    objects = posixpath.normpath(f"{site.remote_root}/.cache/objects")
    return resolved.startswith(f"{objects}/")


def _hash_staged(
    workdir: Path, job_id: str, paths: Iterable[str], stored: dict[str, int]
) -> dict[str, Item]:
    """Describe the staged files.

    `stored` gives the link's mtime of those in a store, which are owner-writable.
    """
    items = {}
    for path in paths:
        staged = _run_path(job_id, f"{_INCOMING}/{path}")
        with (
            open_parent(workdir, staged) as (folder, name),
            open_regular(name, dir_fd=folder) as file,
        ):
            st = os.fstat(file.fileno())
            items[path] = Item(
                path,
                "file",
                hash_open(file),
                None,
                st.st_mode & 0o777 | (0o200 if path in stored else 0),
                stored.get(path, st.st_mtime_ns),
                None,
            )
    return items


class RsyncTransfer:
    """The hub sends the folder over rsync and fetches what the run changed."""

    kind: Literal["rsync"] = "rsync"

    def __init__(
        self,
        *,
        tier: Path | None,
        name_of: Callable[[str], str],
        commit: Callable[[str], Awaitable[str | None]],
    ) -> None:
        self._tier = tier
        self._name_of = name_of
        self._commit = commit

    def mirror_name(self, workdir: str) -> str:
        return self._name_of(workdir)

    async def send(self, site: Site, job_id: str, spec: JobCreate) -> str | None:
        """Make the mirror match the folder and record what was sent.

        Returns the commit of what was sent.
        """
        workdir = Path(spec.workdir_path)
        folder = spec.folder or FolderSend()
        rules = Rules(tuple(folder.exclude), tuple(folder.retrieved), tuple(spec.keep))
        try:
            # An earlier attempt's record does not describe what this one sends.
            await asyncio.to_thread(retire, workdir, job_id)
            items, commit = await self._send_until_still(site, job_id, workdir, rules)
        except FileNotFoundError as exc:
            if await asyncio.to_thread(workdir.is_dir):
                raise
            msg = "the project folder is missing"
            raise LaunchError(msg) from exc
        remote = await list_mirror(site)
        if remote is None:
            msg = "the run's copy on the cluster is gone"
            raise TransportError(msg)
        sent = asdict(Sent(items, remote, rules))
        await asyncio.to_thread(_write_json, workdir, _run_path(job_id, _SENT), sent)
        await asyncio.to_thread(
            _save_mirror_state, workdir, site, _state_of(items, remote)
        )
        return commit

    async def _send_until_still(
        self, site: Site, job_id: str, workdir: Path, rules: Rules
    ) -> tuple[dict[str, Item], str | None]:
        """Send until the folder stayed as it was for a whole round, and commit it."""
        state = await asyncio.to_thread(_load_mirror_state, workdir, site)
        for _ in range(_ROUNDS):
            items, skipped, empty = await asyncio.to_thread(
                scan, workdir, self._tier, rules
            )
            remote = await list_mirror(site) or {}
            if gone := to_delete(items, skipped, remote, rules):
                await remove_paths(site, gone)
            if empty:
                await make_folders(site, empty)
            error = await push(site, workdir, items, to_send(items, state, remote))
            # Between the two scans, so with nothing changed it holds what was sent.
            commit = await self._commit(job_id) if error is None else None
            after, *_ = await asyncio.to_thread(scan, workdir, self._tier, rules)
            if error is None and after == items:
                return items, commit
            if error is None:
                # What stayed as it was need not go again in the next round.
                still = {p: item for p, item in items.items() if after.get(p) == item}
                state |= _state_of(still, await list_mirror(site) or {})
        if error is not None and after == items:
            # The user reads it, so files are named by their path in the project.
            real = await asyncio.to_thread(workdir.resolve)
            for place in (workdir, real, *await physical_paths(site)):
                error = error.replace(f"{place}/", "")
            msg = f"some files could not be sent: {error[-500:]}"
        else:
            msg = "the project folder kept changing while it was being sent"
        raise FolderSendError(msg)

    async def collect(self, site: Site, job_id: str, workdir: str) -> Fetched:
        """Fetch what the run changed into the staging dir, once.

        Raises `DeliveryHeld` to be tried again and `DeliveryLost` when nothing is
        left to fetch.
        """
        folder = Path(workdir)
        base = await asyncio.to_thread(_read_json, folder, _run_path(job_id, _SENT))
        try:
            sent = Sent.from_dict(base)
        except (KeyError, TypeError) as exc:
            msg = "the record of what was sent is gone, so no file was applied"
            raise DeliveryLost(msg) from exc
        record = _run_path(job_id, _FETCHED)
        saved = await asyncio.to_thread(_read_json, folder, record)
        if saved is None:
            try:
                saved = await self._fetch(site, job_id, folder, sent)
            except ConnectionLost as exc:
                raise DeliveryHeld(_UNREACHABLE) from exc
            except TransportError as exc:
                logger.warning(
                    "cannot fetch the files of run %s", job_id, exc_info=True
                )
                raise DeliveryHeld(_NOT_FETCHED) from exc
            # Saved ahead of the record, applied or not, as the mirror holds these.
            state = await asyncio.to_thread(_load_mirror_state, folder, site)
            items = {p: Item(**item) for p, item in saved["items"].items()}
            remote = {p: RemoteItem(**entry) for p, entry in saved["remote"].items()}
            state.update(_state_of(items, remote))
            await asyncio.to_thread(_save_mirror_state, folder, site, state)
            await asyncio.to_thread(_write_json, folder, record, saved)
        return Fetched(
            {p: Item(**item) for p, item in saved["items"].items()},
            folder / _run_path(job_id, _INCOMING),
            sent,
            saved["outside"],
            saved["cleared"],
        )

    async def _fetch(
        self, site: Site, job_id: str, workdir: Path, sent: Sent
    ) -> dict[str, Any]:
        """Pull the run's changes into the staging dir and describe them."""
        remote = await list_mirror(site)
        if remote is None:
            if not await has_root(site):
                # An unmounted file system comes back, and the mirror with it.
                raise DeliveryHeld(_NO_STORAGE)
            msg = "the run's copy on the cluster is gone"
            raise DeliveryLost(msg)
        files, stored, links, outside = [], [], {}, 0
        changed = changed_by_run(sent, remote)
        # A rule that resolves its paths links past a symlink above the root.
        linked = any(entry.kind == "link" for entry in changed.values())
        cleared = cleared_markers(sent, remote)
        absolute = any(output.startswith("/") for output in cleared.values())
        physical = await physical_paths(site) if linked or absolute else {}
        mirror = f"{posixpath.normpath(site.mirror)}/"
        for marker, output in cleared.items():
            cleared[marker] = _as_configured(output, physical).removeprefix(mirror)
        for path, entry in changed.items():
            if entry.kind == "file":
                files.append(path)
                continue
            assert entry.target is not None  # noqa: S101 a listed link has a target
            target = _as_configured(entry.target, physical)
            target = _link_text(site, path, target)
            if _in_store(site, path, target):
                stored.append(path)
            elif link_destination(path, target) is None:
                outside += 1
            else:
                stamp = mtime_ns(entry.mtime)
                links[path] = Item(path, "link", None, target, 0o777, stamp, None)
        if stored:
            # rsync stops at a link to nothing, so ask which of them lead to a file.
            present = await present_files(site, stored)
            outside += len(stored) - len(present)
            files += present
        # Made through `open_parent`, so rsync writes through no link.
        with open_parent(workdir, _run_path(job_id, f"{_INCOMING}/x"), create=True):
            pass
        if files:
            staging = workdir / _run_path(job_id, _INCOMING)
            await pull(site, files, staging)
        times = {p: mtime_ns(remote[p].mtime) for p in stored}
        items = await asyncio.to_thread(_hash_staged, workdir, job_id, files, times)
        items |= links
        return {
            "items": {p: asdict(item) for p, item in items.items()},
            "remote": {p: asdict(remote[p]) for p in items},
            "cleared": cleared_by_run(sent, remote, cleared),
            "outside": outside,
        }
