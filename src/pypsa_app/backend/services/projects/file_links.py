"""Mint file-host links: the access check and path resolution live here only.

Minting and listing only `stat`. A run comparison may hash the current file.
Nothing is copied into the tier.
"""

from __future__ import annotations

import asyncio
import mimetypes
import posixpath
import re
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from sqlalchemy import or_, select

from pypsa_app.backend.bucket import bucket
from pypsa_app.backend.bucket.client import BucketUnavailableError
from pypsa_app.backend.errors import (
    BlobGoneError,
    DomainError,
    ForbiddenError,
    NotFoundError,
    PayloadTooLargeError,
    RunVersionGoneError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.filehost.manifests import ZipEntry, put_manifest
from pypsa_app.backend.filehost.tokens import (
    BlobSource,
    Claims,
    LinkAs,
    Source,
    WorkdirRef,
    ZipSource,
    link_url,
    window_end,
    window_exp,
)
from pypsa_app.backend.models import (
    Project,
    Run,
    RunStatus,
    SnapshotEntryKind,
    StoreSnapshotEntry,
)
from pypsa_app.backend.schemas.project_files import (
    FileSource,
    ProjectFileEntry,
    ProjectFilesListing,
    RunFileComparison,
)
from pypsa_app.backend.services.projects import files
from pypsa_app.backend.services.projects.file_state import FileState
from pypsa_app.backend.services.runs.live import current_run_id, live_run
from pypsa_app.backend.services.store.digest import content_digest
from pypsa_app.backend.services.store.snapshots import (
    run_snapshot,
    snapshot_by_version,
    snapshot_file,
    snapshot_files_under,
)
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.paths import content_store, project_dir
from pypsa_app.backend.workdir.tree import (
    _tier_blob_digest,
    list_workdir,
    resolve_visible,
    resolve_workdir_file,
    walk_visible,
)
from runner.plugin.pypsa_app_snapshot import load_state

if TYPE_CHECKING:
    import os

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import StoreSnapshot


class ProjectGrant(Protocol):
    """The part of the api's `Authorized[Project]` that `mint` reads."""

    @property
    def model(self) -> Project: ...


@dataclass(frozen=True)
class Current:
    pass


@dataclass(frozen=True)
class Version:
    n: int


@dataclass(frozen=True)
class RunAt:
    run_id: uuid.UUID


At = Current | Version | RunAt

_DEFAULT_MODE = 0o100644
_VERSION = re.compile(r"v([0-9]{1,9})")
_RUN = re.compile(r"run:(.+)")


def parse_at(at: str) -> At:
    """`""`, `v<N>` or `run:<id>`, anything else is a 422."""
    if at == "":
        return Current()
    if m := _VERSION.fullmatch(at):
        return Version(int(m[1]))
    if m := _RUN.fullmatch(at):
        try:
            return RunAt(uuid.UUID(m[1]))
        except ValueError:
            pass
    msg = f"Invalid at={at!r}: use '', 'v<N>' or 'run:<id>'"
    raise UnprocessableError(msg)


def _live(run: Run) -> bool:
    return run.status in (RunStatus.QUEUED, RunStatus.RUNNING)


def _snapshot_of(db: Session, project: Project, version: int | Run) -> StoreSnapshot:
    if isinstance(version, Run):
        snapshot = run_snapshot(db, version)
        if snapshot is None or snapshot.project_id != project.id:
            msg = "The files of this run are no longer kept; open the current file"
            raise RunVersionGoneError(msg, version.id)
    else:
        snapshot = snapshot_by_version(db, project.id, version)
        if snapshot is None:
            msg = f"No version {version}"
            raise NotFoundError(msg)
    return snapshot


async def _snapshot_blob(
    db: Session, project: Project, version: int | Run, path: str
) -> BlobSource:
    snapshot = _snapshot_of(db, project, version)
    row = snapshot_file(db, snapshot.id, path)
    if row is None:
        msg = f"File not found in version {snapshot.version}: {path}"
        raise NotFoundError(msg)
    try:
        held = await asyncio.to_thread(content_store().has, row.hash)
    except BucketUnavailableError as exc:
        msg = "The file store is unavailable, try again"
        raise UnavailableError(msg) from exc
    if not held:
        msg = "This file is no longer in the store"
        raise BlobGoneError(msg)
    return BlobSource(row.hash, row.size)


class _WalkState:
    """The project's walk state, read at most once per `mint` call."""

    def __init__(self, project: Project) -> None:
        self._project = project
        self._loaded: tuple[int, dict[str, list[Any]]] | None = None

    def _load(self) -> tuple[int, dict[str, list[Any]]]:
        if self._loaded is None:
            self._loaded = load_state(project_dir(self._project))
        return self._loaded

    def entries(self) -> dict[str, list[Any]]:
        """Return the walk state's entries, `{path: [ino, size, mtime_ns, digest]}`."""
        return self._load()[1]

    def digest(self, path: str, st: os.stat_result) -> str | None:
        """Return the walk state's digest of a file, when its stats still match."""
        written_ns, entries = self._load()
        entry = entries.get(path)
        if (
            entry is not None
            and entry[:3] == [st.st_ino, st.st_size, st.st_mtime_ns]
            and st.st_mtime_ns < written_ns
        ):
            return str(entry[3])
        return None


def _check_snapshot_path(path: str) -> None:
    """Refuse a path a snapshot lookup must not take: escapes and hidden segments.

    A version or settled run is read from its rows, so the current workdir, which
    may have changed since, takes no part in the check.
    """
    parts = path.split("/")
    if path.startswith("/") or ".." in parts:
        msg = "Access denied: Path outside allowed directory"
        raise ForbiddenError(msg)
    if any(part.startswith(".") and part != "." for part in parts):
        msg = f"File not found: {posixpath.basename(path)}"
        raise NotFoundError(msg)


async def _check_path(db: Session, project: Project, path: str, at: At) -> None:
    """Refuses escapes and dot segments before any lookup.

    A current file is resolved against the workdir. A snapshot is not, so a folder
    that left the project since the version is still reachable there.
    """
    if _settled(db, project, at) is None:
        await asyncio.to_thread(resolve_visible, project, path, must_exist=False)
    else:
        _check_snapshot_path(path)


def _is_directory(project: Project, path: str) -> bool:
    try:
        return resolve_visible(project, path, must_exist=True, fetch=False).is_dir()
    except DomainError:
        return False


def _current_on_disk(
    project: Project, path: str, current_run: str | None, walk: _WalkState
) -> Source:
    """Return the current state of a file, all filesystem work and no session."""
    return _current_with_mtime(project, path, current_run, walk)[0]


def _current_with_mtime(
    project: Project, path: str, current_run: str | None, walk: _WalkState
) -> tuple[WorkdirRef | BlobSource, int, int]:
    """`_current_on_disk` with the file's mtime and mode, from one stat.

    A lazy link takes its mtime from the walk state and the default mode.
    """
    if _is_directory(project, path):
        msg = "A directory can only be linked as a zip"
        raise UnprocessableError(msg)
    try:
        state = files.peek_on_disk(project, [path], current_run, walk.entries)[0]
        files.raise_unless_servable(project, state)
        target = resolve_visible(project, path, must_exist=True, fetch=False)
        digest = _tier_blob_digest(target)
        if digest is None:
            st = target.stat()
            ref = WorkdirRef(
                str(target),
                st.st_ino,
                st.st_size,
                st.st_mtime_ns,
                walk.digest(path, st),
            )
            return ref, ref.mtime_ns, st.st_mode
        if not target.exists() and bucket() is None:
            # No bucket to serve a cold blob from, so fetch it as a download would.
            resolve_workdir_file(project, path)
            if not content_store().has(digest):
                msg = "This file is no longer in the store"
                raise BlobGoneError(msg)
        size = state.size
        if size is None:
            size = content_store().size(digest)
    except FileNotFoundError:
        msg = f"File not found: {path}"
        raise NotFoundError(msg) from None
    if size is None or state.mtime_ns is None:
        msg = f"File not found: {path}"
        raise NotFoundError(msg)
    return BlobSource(digest, size), state.mtime_ns, _DEFAULT_MODE


def _settled(db: Session, project: Project, at: At) -> int | Run | None:
    """Return the version or settled run whose snapshot answers `at`.

    None for the disk.
    """
    if isinstance(at, Version):
        if not settings.snapshots_enabled:
            msg = "Local mode keeps no versions"
            raise NotFoundError(msg)
        return at.n
    if isinstance(at, RunAt):
        run = db.get(Run, at.run_id)
        if run is None or run.project_id != project.id:
            msg = "Run not found"
            raise NotFoundError(msg)
        # A pending proposal (`published is False`) has no snapshot yet: not settled.
        if settings.snapshots_enabled and not (_live(run) or run.published is False):
            return run
    return None


async def _resolve(
    db: Session,
    project: Project,
    path: str,
    at: At,
    current_run: str | None,
    walk: _WalkState,
) -> Source:
    settled = _settled(db, project, at)
    if settled is not None:
        return await _snapshot_blob(db, project, settled, path)
    return await asyncio.to_thread(_current_on_disk, project, path, current_run, walk)


def _zip_current_entries(
    project: Project, path: str, current_run: str | None, walk: _WalkState
) -> list[ZipEntry]:
    """Return the files of a directory as they are on disk.

    All filesystem work, no session.
    """
    try:
        top = resolve_visible(project, path, must_exist=True, fetch=False)
    except NotFoundError:
        files.raise_unless_servable(project, FileState(path, "missing"))
        raise
    if not top.is_dir():
        msg = "Only a folder can be zipped"
        raise UnprocessableError(msg)
    prefix = posixpath.basename(path)
    entries: list[ZipEntry] = []
    for inner, _target in walk_visible(project, path, fetch=False):
        if not all(_plain_name(part) for part in inner.split("/")):
            continue
        if len(entries) >= settings.store.file_link_zip_max_entries:
            msg = (
                "This folder has more than "
                f"{settings.store.file_link_zip_max_entries} files to zip"
            )
            raise PayloadTooLargeError(msg)
        rel = posixpath.join(path, inner) if path else inner
        source, mtime_ns, mode = _current_with_mtime(project, rel, current_run, walk)
        entries.append(
            ZipEntry(posixpath.join(prefix, inner), mode, source.size, mtime_ns, source)
        )
    return entries


def _plain_name(name: str) -> bool:
    """Return whether a name is one a zip can carry.

    Not hidden, no backslash, valid UTF-8.
    """
    if name.startswith(".") or "\\" in name:
        return False
    try:
        name.encode()
    except UnicodeEncodeError:
        return False
    return True


def _snapshot_dir_exists(db: Session, snapshot: StoreSnapshot, path: str) -> bool:
    """Whether a DIR row names `path` or sits under it, for a folder with no files."""
    return (
        db.scalars(
            select(StoreSnapshotEntry.id)
            .where(
                StoreSnapshotEntry.snapshot_id == snapshot.id,
                StoreSnapshotEntry.kind == SnapshotEntryKind.DIR,
                or_(
                    StoreSnapshotEntry.path == path,
                    StoreSnapshotEntry.path.startswith(path + "/", autoescape=True),
                ),
            )
            .limit(1)
        ).first()
        is not None
    )


def _snapshot_entries(
    db: Session, project: Project, version: int | Run, path: str
) -> list[ZipEntry]:
    """Return the visible files of a snapshot folder.

    Plain values read with the session.
    """
    snapshot = _snapshot_of(db, project, version)
    rows = snapshot_files_under(db, snapshot.id, path)
    if not rows and path and not _snapshot_dir_exists(db, snapshot, path):
        msg = f"Folder not found in version {snapshot.version}: {path}"
        raise NotFoundError(msg)
    entries: list[ZipEntry] = []
    for row in rows:
        inner = row.key.removeprefix(path + "/") if path else row.key
        if not all(_plain_name(part) for part in inner.split("/")):
            continue
        if len(entries) >= settings.store.file_link_zip_max_entries:
            msg = (
                "This folder has more than "
                f"{settings.store.file_link_zip_max_entries} files to zip"
            )
            raise PayloadTooLargeError(msg)
        entries.append(
            ZipEntry(
                posixpath.join(posixpath.basename(path), inner),
                row.mode if row.mode is not None else _DEFAULT_MODE,
                row.size,
                row.mtime_ns or 0,
                BlobSource(row.hash, row.size),
            )
        )
    return entries


# Bucket heads in flight at once while checking the blobs of one zip.
_HEAD_WORKERS = 8


class _Presence:
    """Whether the store holds a blob, asked at most once per digest."""

    def __init__(self) -> None:
        self._known: dict[str, bool] = {}

    def require(self, entries: list[ZipEntry]) -> None:
        """Raise unless the store holds every blob the entries name."""
        digests = {e.source.digest for e in entries if isinstance(e.source, BlobSource)}
        unknown = sorted(digests - self._known.keys())
        if unknown:
            store = content_store()
            workers = min(_HEAD_WORKERS, len(unknown))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                asked = [(d, pool.submit(store.has, d)) for d in unknown]
            for digest, future in asked:
                try:
                    self._known[digest] = future.result()
                except BucketUnavailableError as exc:
                    # Unknown, not absent: a retryable error for this item only.
                    msg = "The file store is unavailable, try again"
                    raise UnavailableError(msg) from exc
        if not all(self._known[d] for d in digests):
            msg = "This file is no longer in the store"
            raise BlobGoneError(msg)


def _ttl(as_: LinkAs) -> int:
    inline = as_ in ("inline", "text")
    store = settings.store
    return store.file_link_inline_ttl if inline else store.file_link_download_ttl


async def _mint_zip(
    db: Session,
    project: Project,
    path: str,
    at: At,
    *,
    now: float,
    current_run: str | None,
    walk: _WalkState,
) -> Claims:
    path = files.normalize(path)
    settled = _settled(db, project, at)
    if settled is None:
        found = await asyncio.to_thread(
            _zip_current_entries, project, path, current_run, walk
        )
    else:
        # Rows are read here with the session, the blob checks run in a thread.
        found = _snapshot_entries(db, project, settled, path)
    await asyncio.to_thread(_Presence().require, found)
    found.sort(key=lambda e: e.path)
    ttl = _ttl("zip")
    # Outlives the longest URL, which is the lifetime plus half a window.
    digest, total = await asyncio.to_thread(put_manifest, found, ttl + max(ttl // 2, 1))
    name = (posixpath.basename(path) or project.name or "project").replace("/", "_")
    return Claims(
        source=ZipSource(digest, total),
        as_="zip",
        filename=f"{name}.zip",
        exp=window_exp(now, ttl),
    )


async def _mint_item(
    db: Session,
    project: Project,
    path: str,
    at: At,
    as_: LinkAs,
    *,
    now: float,
    walk: _WalkState,
) -> Claims:
    await _check_path(db, project, path, at)
    if _settled(db, project, at) is None:
        await files.fill_for_paths(db, project, [files.normalize(path)])
    current_run = current_run_id(db, project)
    if as_ == "zip":
        return await _mint_zip(
            db, project, path, at, now=now, current_run=current_run, walk=walk
        )
    path = files.normalize(path)
    source = await _resolve(db, project, path, at, current_run, walk)
    return Claims(
        source=source,
        as_=as_,
        filename=posixpath.basename(path),
        exp=window_exp(now, _ttl(as_)),
    )


@dataclass(frozen=True)
class MintedUrl:
    """A file-host URL, the end of the window it is stable in and the file's source."""

    url: str
    window_end: int
    source: FileSource


async def mint_url(
    db: Session,
    auth: ProjectGrant,
    path: str,
    *,
    at: str,
    as_: LinkAs,
    origin: str,
    now: float,
) -> MintedUrl:
    """Return the file-host URL of one file. The caller has authorized `auth`.

    Raises the `DomainError` of a missing, forbidden or invalid file.
    """
    project = auth.model
    parsed = parse_at(at)
    claims = await _mint_item(
        db,
        project,
        path,
        parsed,
        as_,
        now=now,
        walk=_WalkState(project),
    )
    return MintedUrl(
        url=link_url(origin, claims, settings.file_host_keyring),
        window_end=window_end(now, _ttl(as_)),
        source="current" if _settled(db, project, parsed) is None else "version",
    )


def _media_type(name: str) -> str | None:
    return mimetypes.guess_type(name)[0]


def _disk_digest(project: Project, path: str, walk: _WalkState) -> str | None:
    """Return a file's digest from its store link or a fresh walk state.

    Never by reading.
    """
    try:
        target = resolve_visible(project, path, must_exist=True, fetch=False)
        return _tier_blob_digest(target) or walk.digest(path, target.stat())
    except (DomainError, OSError):
        return None


def _current_children(project: Project, path: str) -> list[ProjectFileEntry]:
    """Return the children of a directory on the hub.

    All filesystem work and no session.
    """
    walk = _WalkState(project)
    return [
        ProjectFileEntry(
            name=e.name,
            path=e.path,
            kind=e.kind,
            size=e.size,
            media_type=_media_type(e.name) if e.kind == "file" else None,
            digest=_disk_digest(project, e.path, walk) if e.kind == "file" else None,
        )
        for e in list_workdir(project, path)
    ]


def _snapshot_children(
    db: Session, project: Project, version: int | Run, path: str
) -> list[ProjectFileEntry]:
    """Return the children of a snapshot directory, from its pointer and entry rows."""
    snapshot = _snapshot_of(db, project, version)
    prefix = path + "/" if path else ""
    dirs: set[str] = set()
    children: list[ProjectFileEntry] = []
    for row in snapshot_files_under(db, snapshot.id, path):
        name, _, rest = row.key.removeprefix(prefix).partition("/")
        if name.startswith("."):
            continue
        if rest:
            dirs.add(name)
        else:
            children.append(
                ProjectFileEntry(
                    name=name,
                    path=row.key,
                    kind="file",
                    size=row.size,
                    media_type=_media_type(name),
                    digest=row.hash,
                )
            )
    found = bool(children or dirs or not path)
    for entry in db.scalars(
        select(StoreSnapshotEntry).where(
            StoreSnapshotEntry.snapshot_id == snapshot.id,
            StoreSnapshotEntry.kind == SnapshotEntryKind.DIR,
            or_(
                StoreSnapshotEntry.path == path,
                StoreSnapshotEntry.path.startswith(prefix, autoescape=True),
            ),
        )
    ):
        found = True
        name = entry.path.removeprefix(prefix).partition("/")[0]
        if name and entry.path != path and not name.startswith("."):
            dirs.add(name)
    if not found:
        msg = f"Folder not found in version {snapshot.version}: {path}"
        raise NotFoundError(msg)
    children.extend(
        ProjectFileEntry(
            name=d,
            path=prefix + d,
            kind="dir",
            size=None,
            media_type=None,
            digest=None,
        )
        for d in dirs
    )
    children.sort(key=lambda e: (e.kind != "dir", e.name.lower()))
    return children


async def list_files(
    db: Session, auth: ProjectGrant, path: str, at: str
) -> ProjectFilesListing:
    """Return the children of a directory at `at`.

    Digests from links, walk state or rows.
    """
    project = auth.model
    here = files.normalize(path)
    point = parse_at(at)
    await _check_path(db, project, here, point)
    settled = _settled(db, project, point)
    if settled is not None:
        return ProjectFilesListing(
            path=here,
            at=at,
            entries=_snapshot_children(db, project, settled, here),
            stale=False,
            run_id=None,
            source="version",
        )
    live = live_run(db, project)
    entries = await asyncio.to_thread(_current_children, project, here)
    return ProjectFilesListing(
        path=here,
        at=at,
        entries=entries,
        stale=live is not None,
        run_id=str(live.id) if live else None,
        source="current",
    )


def _differs_from(
    project: Project, path: str, kept: BlobSource, live: str | None
) -> bool:
    """Whether the current file is missing or is not `kept`, hashing only at a tie.

    A file a live run holds back is unknown, so it does not differ.
    """
    walk = _WalkState(project)
    digest = _disk_digest(project, path, walk)
    if digest == kept.digest:
        return False
    [state] = files.peek_on_disk(project, [path], live, walk.entries)
    if state.state == "live":
        return False
    if state.state != "present" or state.size != kept.size or digest is not None:
        return True
    try:
        target = resolve_visible(project, path, must_exist=True, fetch=False)
        return content_digest(target)[1] != kept.digest
    except (NotFoundError, FileNotFoundError):
        return True


async def compare_run_file(
    db: Session, auth: ProjectGrant, path: str, run_id: uuid.UUID
) -> RunFileComparison:
    """Compare the version of `path` that run `run_id` kept with the current file."""
    project = auth.model
    here = files.normalize(path)
    point = RunAt(run_id)
    await _check_path(db, project, here, point)
    settled = _settled(db, project, point)
    kept = None
    if settled is not None:
        try:
            kept = await _snapshot_blob(db, project, settled, here)
        except NotFoundError:  # snapshot dropped, path not in it, or blob gone
            kept = None
    if kept is None:
        return RunFileComparison(kept=False, differs=False)
    live = current_run_id(db, project)
    differs = await asyncio.to_thread(_differs_from, project, here, kept, live)
    return RunFileComparison(kept=True, differs=differs)
