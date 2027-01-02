"""The commands that list, change and copy a run's mirror on a cluster."""

from __future__ import annotations

import asyncio
import os
import re
import shlex
import tempfile
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from runner._errors import ConnectionLost, LaunchError, TransportError
from runner._folder import PARTIAL_DIR, RemoteItem
from runner.plugin.pypsa_app_snapshot import EXCLUDED

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from runner._folder import Item
    from runner._transfer import Site
    from runner._transports.ssh import SshSession

# Over a whole project, as rsync's own timeout ends a stalled connection earlier.
_TRANSFER_TIMEOUT = 6 * 3600.0
_LIST_TIMEOUT = 900.0
# A large mirror lists many paths.
_MAX_LISTING = 64 * 1024 * 1024
_COMMON_FLAGS = ("-0", f"--partial-dir={PARTIAL_DIR}", "--timeout=60")
# Some listed files were not transferred, or vanished on the way.
_INCOMPLETE = frozenset({23, 24})
# Socket, protocol stream and timeout errors, as the session handles ssh's own 255.
_DISCONNECTED = frozenset({10, 12, 30, 35})
_MIRROR_GONE = 3


def _find_command(mirror: str) -> str:
    pruned = " -o ".join(f"-path {shlex.quote(f'./{p}')}" for p in EXCLUDED)
    quoted = shlex.quote(mirror)
    return (
        f"[ -d {quoted} ] || exit {_MIRROR_GONE}; cd {quoted} && "
        f"find . -mindepth 1 \\( -name .git -o {pruned} \\) -prune -o "
        "\\( -type f -o -type l \\) "
        "-printf '%P\\0%y\\0%s\\0%T@\\0%C@\\0%i\\0%l\\0%Y\\0'"
    )


def _parse_listing(text: str) -> dict[str, RemoteItem]:
    fields = text.split("\0")[:-1]
    entries = {}
    for path, kind, size, mtime, ctime, inode, target, leads_to in zip(
        *[iter(fields)] * 8, strict=True
    ):
        # A name that is no UTF-8 cannot be given back to the cluster.
        if "\ufffd" in path:
            continue
        link = kind == "l"
        entries[path] = RemoteItem(
            path,
            "link" if link else "file",
            size,
            mtime,
            ctime,
            inode,
            target if link else None,
            dangling=leads_to == "N",
        )
    return entries


async def list_mirror(site: Site) -> dict[str, RemoteItem] | None:
    """List the files and links of the mirror, None when it does not exist."""
    result = await site.session.run(
        _find_command(site.mirror),
        check=False,
        timeout=_LIST_TIMEOUT,
        max_output=_MAX_LISTING,
    )
    if result.exit_status == _MIRROR_GONE:
        return None
    if result.exit_status != 0:
        msg = f"cannot list the run's copy: {result.stderr.strip()[-500:]}"
        raise TransportError(msg)
    return await asyncio.to_thread(_parse_listing, result.stdout)


async def has_root(site: Site) -> bool:
    """Whether the remote root is there."""
    root = f"[ -d {shlex.quote(site.remote_root)} ]"
    return (await site.session.run(root, check=False)).exit_status == 0


def _nul(paths: Iterable[str]) -> bytes:
    return b"".join(os.fsencode(p) + b"\0" for p in sorted(paths))


async def _on_paths(site: Site, script: str, paths: Iterable[str]) -> str:
    """Run the sh `script` in the mirror with `paths` as its arguments."""
    result = await site.session.run(
        f"cd {shlex.quote(site.mirror)} && xargs -0 sh -c {shlex.quote(script)} sh",
        stdin=_nul(paths),
        timeout=_LIST_TIMEOUT,
        max_output=_MAX_LISTING,
    )
    return result.stdout


# Folders the removal empties go too, as one may be a file here now.
_REMOVE = (
    'rm -f -- "$@" || exit 1; for p; do case $p in */*) '
    'rmdir -p -- "${p%/*}" 2>/dev/null;; esac; done; true'
)
_MAKE_FOLDERS = 'mkdir -p -- "$@"'
_LINK = (
    'mkdir -p -- "$(dirname -- "$2")" && '
    'if [ -d "$2" ] && [ ! -L "$2" ]; then rmdir -- "$2"; fi && '
    'rm -f -- "$2" && ln -s -- "$1" "$2"'
)
_PRESENT = 'for p; do if [ -f "$p" ]; then printf "%s\\0" "$p"; fi; done'
# Links and files with a second name are skipped, as a chmod would reach the store.
_WRITABLE = 'find "$@" -prune -type f -links 1 -exec chmod u+w {} +'
# Each argument is a time, a space and a path.
_TOUCH = 'for p; do touch -h -d "${p%% *}" -- "${p#* }" || exit 1; done'


def _escaped(path: str) -> str:
    """Escape `path` for the remote shell, without quotes.

    openrsync takes `--rsync-path` apart at spaces and quotes before ssh joins it.
    """
    if "'" in path or '"' in path:
        msg = "the remote root must not contain quotes"
        raise LaunchError(msg)
    return re.sub(r"([^\w./-])", r"\\\1", path)


async def _rsync(
    session: SshSession,
    mirror: str,
    paths: Iterable[str],
    flags: str,
    source: str,
    target: str,
) -> str | None:
    """Move `paths` between a local folder and the mirror, named `/` in the list.

    Returns rsync's error when some of them were left behind.
    """
    with tempfile.NamedTemporaryFile(prefix="pypsa-app-files-") as listing:
        # The `/` keeps rsync from reading a `#` or `;` name as a comment, where `./`
        # would send the source root's mode.
        listing.write(_nul(f"/{p}" for p in paths))
        listing.flush()
        result = await session.rsync(
            [
                flags,
                *_COMMON_FLAGS,
                f"--files-from={listing.name}",
                # Not every rsync quotes a remote path for the remote shell.
                f"--rsync-path=cd {_escaped(mirror)} && rsync",
                source,
                target,
            ],
            timeout=_TRANSFER_TIMEOUT,
            check=False,
        )
    if result.exit_status == 0:
        return None
    msg = result.stderr.strip() or f"rsync failed (exit {result.exit_status})"
    if result.exit_status in _INCOMPLETE:
        return msg
    lost = result.exit_status in _DISCONNECTED
    raise (ConnectionLost if lost else TransportError)(msg[-500:])


async def remove_paths(site: Site, paths: Iterable[str]) -> None:
    """Remove the paths from the mirror, and the folders that empties."""
    await _on_paths(site, _REMOVE, paths)


async def make_folders(site: Site, paths: Iterable[str]) -> None:
    """Make the folders in the mirror."""
    await _on_paths(site, _MAKE_FOLDERS, paths)


async def present_files(site: Site, paths: Iterable[str]) -> list[str]:
    """Return those of `paths` that lead to a file in the mirror."""
    return (await _on_paths(site, _PRESENT, paths)).split("\0")[:-1]


async def make_links(site: Site, links: Iterable[Item]) -> None:
    """Make the links in the mirror.

    Not by rsync, as openrsync follows a listed link and fails where it leads nowhere,
    and a local link may name its target by a path that means nothing here.
    """
    pairs = []
    for item in links:
        assert item.target is not None  # noqa: S101 a link has a target
        pairs += [os.fsencode(item.target), os.fsencode(item.path)]
    await site.session.run(
        f"cd {shlex.quote(site.mirror)} && xargs -0 -n 2 sh -c {shlex.quote(_LINK)} sh",
        stdin=b"".join(text + b"\0" for text in pairs),
        timeout=_LIST_TIMEOUT,
    )


async def push(
    site: Site, workdir: Path, items: dict[str, Item], selected: set[str]
) -> str | None:
    """Put the `selected` paths in the mirror, returning why some did not arrive."""
    files = [p for p in selected if items[p].kind == "file"]
    links = [items[p] for p in sorted(selected) if items[p].kind == "link"]
    error = None
    if files:
        login = site.session.target.login
        error = await _rsync(
            site.session, site.mirror, files, "-LptI", f"{workdir}/", f"{login}:./"
        )
        stored = [p for p in files if items[p].source is not None]
        # A file that did not arrive is sent again, and may not be there to change.
        if error is None and stored:
            await _on_paths(site, _WRITABLE, [f"./{p}" for p in stored])
            # rsync gave them the time of the store object, often older than the inputs.
            stamps = [f"{iso_time(items[p].mtime_ns)} {p}" for p in stored]
            await _on_paths(site, _TOUCH, stamps)
    if links:
        await make_links(site, links)
        # Snakemake reads a link newer than an output as a changed input.
        stamps = [f"{iso_time(item.mtime_ns)} {item.path}" for item in links]
        await _on_paths(site, _TOUCH, stamps)
    return error


async def pull(site: Site, files: Iterable[str], staging: Path) -> None:
    """Copy `files` of the mirror to `staging`, all of them or an error."""
    login = site.session.target.login
    error = await _rsync(
        site.session, site.mirror, files, "-Lpt", f"{login}:./", f"{staging}/"
    )
    if error is not None:
        msg = f"rsync left files behind: {error[-500:]}"
        raise TransportError(msg)


async def physical_paths(site: Site) -> dict[str, str]:
    """Map the physical path of the mirror and of the root to the configured one."""
    places = (site.mirror, site.remote_root)
    result = await site.session.run(
        "; ".join(f"readlink -f {shlex.quote(place)}" for place in places)
    )
    return dict(zip(result.stdout.splitlines(), places, strict=True))


def mtime_ns(printed: str) -> int:
    seconds, _, fraction = printed.partition(".")
    return int(seconds) * 10**9 + int(fraction[:9].ljust(9, "0"))


def iso_time(mtime_ns: int) -> str:
    """Return the time as both GNU and BSD `touch` read it."""
    seconds, fraction = divmod(mtime_ns, 10**9)
    whole = datetime.fromtimestamp(seconds, UTC)
    return f"{whole:%Y-%m-%dT%H:%M:%S}.{fraction:09d}Z"
