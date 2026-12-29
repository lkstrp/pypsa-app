"""The hub as a publishing site: request rows, an in-process store, one publish.

Every change that should reach the snapshot inserts a `StorePublishRequest` and
makes sure a `publish` job is open. The job consumes the requests under the
project row lock, so no change is lost between a walk and the job's mark-done.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import logging
import os
import shutil
import uuid
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, get_args

from sqlalchemy import and_, or_, select, text, true, update

from pypsa_app.backend.bucket import bucket
from pypsa_app.backend.bucket.client import BUCKET_ERRORS
from pypsa_app.backend.database import get_engine, new_session
from pypsa_app.backend.errors import (
    BlobCorruptError,
    NotFoundError,
    UnavailableError,
)
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import (
    Job,
    Project,
    Run,
    RunStatus,
    SnapshotCause,
    StorePublishRequest,
)
from pypsa_app.backend.schemas.store import (
    SnapshotCauseName,
    SnapshotEntry,
    SnapshotFile,
    SnapshotPublish,
    UploadChunked,
    UploadComplete,
    UploadParts,
    UploadPresent,
    UploadRequest,
)
from pypsa_app.backend.services.katalog import blobs as katalog_blobs
from pypsa_app.backend.services.projects.template import template_holder_ids
from pypsa_app.backend.services.runs.compute import fetch_from_sites
from pypsa_app.backend.services.runs.live import live_run
from pypsa_app.backend.services.store import snapshots, uploads
from pypsa_app.backend.services.store.tier import BlobTier, durable_tier
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir import git, history, tree
from pypsa_app.backend.workdir.paths import (
    content_store,
    is_half_rebuilt,
    local_store,
    project_dir,
    rebuild_marker,
    snapshot_marker,
    store_dir,
    workdir_locks_dir,
)
from pypsa_app.backend.workflows.profile import retrieved_rows
from runner.plugin.pypsa_app_snapshot import (
    EntryRow,
    FileRow,
    Header,
    Materialised,
    Producer,
    Published,
    PublishResult,
    Snapshot,
    StoreError,
    Upload,
    fetch_blob,
    fetch_lazy,
    load_state,
    materialise,
    prefetch,
    publish,
    tier_object,
)
from runner.sitetier import tier_root

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Sequence
    from contextlib import AbstractContextManager

    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

_LINK_ENTRY = 5  # a walk state entry of a link: inode 0, size, mtime, hash, mode


# Narrows the runner plugin's plain-str cause, raising KeyError on an unknown one.
_CAUSES: dict[str, SnapshotCauseName] = {c: c for c in get_args(SnapshotCauseName)}


def _under(path: str, prefixes: Sequence[str]) -> bool:
    return any(path == p or path.startswith(f"{p}/") for p in prefixes)


class HubStore:
    """The `SnapshotStore` of the hub itself, calling the store services in-process.

    Rows under `held` prefixes belong to another site, so a publish does not need
    their blobs in the tier.
    """

    def __init__(
        self,
        db_factory: Callable[[], AbstractContextManager[Session]],
        tier: BlobTier,
        project_id: uuid.UUID,
        run_id: str | None = None,
        *,
        held: Sequence[str] = (),
    ) -> None:
        self._db = db_factory
        self._tier = tier
        self._project_id = project_id
        self._run_id = None if run_id is None else uuid.UUID(run_id)
        self._held = tuple(held)

    def request_upload(
        self,
        hash: str,  # noqa: A002
        size: int,
        *,
        source: Path | None = None,
    ) -> Upload:
        if bucket() is None:
            return self._upload_local(hash, size, source)
        with self._db() as db:
            got = uploads.request_upload(
                db, UploadRequest(hash=hash, size=size), self._run_id
            )
        if isinstance(got, UploadPresent):
            return Upload("present")
        if isinstance(got, UploadChunked):
            return Upload("chunked", part_size=got.part_size)
        return Upload("single", url=got.url)

    def _upload_local(self, digest: str, size: int, source: Path | None) -> Upload:
        local = local_store()
        if local.size(digest) == size:
            return Upload("present")
        if source is None:
            msg = f"No source for blob {digest}"
            raise FileNotFoundError(msg)
        if local.put(source, expect=digest) != digest:
            msg = f"{source} changed while it was published"
            raise OSError(msg)
        return Upload("present")

    def request_parts(
        self,
        hash: str,  # noqa: A002
        size: int,
        parts: list[str],
    ) -> list[str | None]:
        with self._db() as db:
            return uploads.request_part_urls(
                db, UploadParts(hash=hash, size=size, parts=parts), self._run_id
            ).urls

    def complete_upload(
        self,
        hash: str,  # noqa: A002
        size: int,
        parts: list[str] | None,
    ) -> None:
        with self._db() as db:
            uploads.complete_upload(
                db, UploadComplete(hash=hash, size=size, parts=parts)
            )

    def publish(
        self,
        header: Header,
        files: list[FileRow],
        entries: list[EntryRow],
        *,
        held: Sequence[str] = (),
    ) -> Published:
        with snapshots.refusing_invalid_publish():
            body = SnapshotPublish(
                base_version=header.base_version,
                bundle_hash=header.bundle_hash,
                refs_digest=header.refs_digest,
                origin_url=header.origin_url,
                pinned_ref=header.pinned_ref,
                git_sha=header.git_sha,
                tracked_links=header.tracked_links,
                run_id=None if header.run_id is None else uuid.UUID(header.run_id),
                message_id=None
                if header.message_id is None
                else uuid.UUID(header.message_id),
                cause=_CAUSES[header.cause],
                files=[
                    SnapshotFile(
                        path=f.path,
                        hash=f.hash,
                        size=f.size,
                        mtime_ns=f.mtime_ns,
                        mode=f.mode,
                        tracked=f.tracked,
                    )
                    for f in files
                ],
                entries=[
                    SnapshotEntry(
                        path=e.path,
                        kind=e.kind,
                        target=e.target,
                        mtime_ns=e.mtime_ns,
                        mode=e.mode,
                    )
                    for e in entries
                ],
                held=list(held),
            )
        with self._db() as db:
            done = snapshots.commit_proposal(
                db,
                self._tier,
                self._project_id,
                body,
                caller_run_id=None,
                # The hub publishes its own run's tree, so it acknowledges it.
                acknowledge=True,
                site_held={
                    f.hash: f.size for f in body.files if _under(f.path, self._held)
                },
            )
        return Published(done.version, done.written, done.merged, list(done.conflicts))

    def snapshot(self, version: int | None) -> Snapshot | None:
        with self._db() as db:
            try:
                got = snapshots.read_snapshot(db, self._project_id, version)
            except NotFoundError:
                return None
        return Snapshot(
            Header(
                version=got.version,
                base_version=got.base_version,
                bundle_hash=got.bundle_hash,
                refs_digest=got.refs_digest,
                origin_url=got.origin_url,
                pinned_ref=got.pinned_ref,
                git_sha=got.git_sha,
                tracked_links=got.tracked_links,
                run_id=None if got.run_id is None else str(got.run_id),
                message_id=None if got.message_id is None else str(got.message_id),
                cause=got.cause,
                base_bundle_hash=got.base_bundle_hash,
            ),
            [
                FileRow(f.path, f.hash, f.size, f.mtime_ns, f.mode, f.tracked)
                for f in got.files
            ],
            [
                EntryRow(e.path, e.kind, e.target, e.mtime_ns, e.mode)
                for e in got.entries
            ],
        )

    def fetch(self, digest: str, dest: Path) -> None:
        with content_store().open(digest) as src, dest.open("wb") as out:
            shutil.copyfileobj(src, out)


def fetch_into_tier(digest: str, size: int | None) -> Path:
    """Download a blob into the hub's tier.

    The source is the bucket, else the Katalog. Without a bucket it is the Katalog
    for what it names, else a cluster.
    """
    if bucket() is None:
        if katalog_blobs.names(digest):
            return katalog_blobs.fetch(digest)
        return fetch_from_sites(digest)
    tier = Path(tier_root(str(store_dir())))
    store = HubStore(new_session, durable_tier(), uuid.UUID(int=0))
    try:
        fetch_blob(store, tier, digest, size)
    except FileNotFoundError as e:
        if katalog_blobs.names(digest):
            return katalog_blobs.fetch(digest)
        msg = f"Blob {digest} is not in the store"
        raise NotFoundError(msg) from e
    except StoreError as e:
        msg = f"Blob {digest} does not match its hash"
        raise BlobCorruptError(msg, digest) from e
    except BUCKET_ERRORS as e:
        msg = f"The store did not deliver the blob {digest}"
        raise UnavailableError(msg) from e
    return tier_object(tier, digest)


tree.register_tier_fetcher(fetch_into_tier)


def request_publish(
    db: Session,
    project_id: uuid.UUID,
    *,
    cause: str,
    run_id: uuid.UUID | None = None,
    message_id: uuid.UUID | None = None,
) -> None:
    """Ask for the project to be snapshotted.

    This runs under the project row lock the job's mark-done takes. The caller
    commits.
    """
    if not settings.store_bucket_enabled:
        return
    db.scalar(select(Project.id).where(Project.id == project_id).with_for_update())
    db.add(
        StorePublishRequest(
            project_id=project_id,
            cause=SnapshotCause(cause),
            run_id=run_id,
            message_id=message_id,
        )
    )
    if run_id is not None:
        db.execute(update(Run).where(Run.id == run_id).values(published=False))
    db.flush()
    queue.enqueue(
        db, "publish", project_id, group_key=f"project:{project_id}", wake=True
    )


def publish_project(
    project_id: uuid.UUID, *, cause: str | None = None
) -> PublishResult:
    """Publish the project's workdir as one snapshot, consuming its pending requests."""
    with new_session() as db:
        project = db.get(Project, project_id)
        if project is None:
            return PublishResult(None, written=False, uploaded=0)
        workdir = project_dir(project)
        held = retrieved_rows(project)
        history_ref = history.history_ref(project)
        requests = list(
            db.scalars(
                select(StorePublishRequest)
                .where(StorePublishRequest.project_id == project_id)
                .order_by(StorePublishRequest.created_at, StorePublishRequest.id)
            )
        )
        last_run = max((i for i, r in enumerate(requests) if r.run_id), default=None)
        run_id = None if last_run is None else requests[last_run].run_id
        later = [] if last_run is None else requests[last_run + 1 :]
        if cause is None:
            cause = requests[-1].cause.value if requests else SnapshotCause.WRITE.value

    if workdir.is_dir():
        with workdir_lock(project_id):
            result = _publish_and_mark(
                project_id,
                workdir,
                Producer(
                    cause=cause,
                    run_id=None if run_id is None else str(run_id),
                    message_id=_newest_message_id(requests),
                ),
                held,
                history_ref=history_ref,
            )
            # The store answers a settled run without reading the files sent, so
            # the later requests may still be uncovered.
            if later and not result.written:
                result = _publish_and_mark(
                    project_id,
                    workdir,
                    Producer(
                        cause=cause, run_id=None, message_id=_newest_message_id(later)
                    ),
                    held,
                    history_ref=history_ref,
                )
    else:
        result = PublishResult(None, written=False, uploaded=0)

    spend_requests(requests)
    return result


def _newest_message_id(requests: Sequence[StorePublishRequest]) -> str | None:
    """Return the message id of the newest request that has one."""
    return next((str(r.message_id) for r in reversed(requests) if r.message_id), None)


def _publish_and_mark(
    project_id: uuid.UUID,
    workdir: Path,
    producer: Producer,
    held: Sequence[str],
    *,
    history_ref: str | None,
) -> PublishResult:
    """Publish `workdir` and move its marker, unless the answer was a merge."""
    result = _publish(project_id, workdir, producer, held, history_ref=history_ref)
    # A replayed run can answer with a version older than the workdir holds.
    if (
        result.version is not None
        and not result.merged
        and (result.written or result.version >= (_marker_version(workdir) or 0))
    ):
        _write_marker(workdir, result.version, _marker_held(workdir))
    return result


def undelivered_rows(project: Project) -> list[FileRow]:
    """Return the untracked retrieved rows of the workdir's snapshot not delivered.

    In a provisioned project, an absent row whose blob the tier has was deleted.
    """
    workdir = project_dir(project)
    version = _marker_version(workdir)
    retrieved = retrieved_rows(project)
    if version is None or not retrieved:
        return []
    snapshot = HubStore(new_session, durable_tier(), project.id).snapshot(version)
    if snapshot is None:
        return []
    tier = Path(tier_root(str(store_dir())))
    return [
        row
        for row in snapshot.files
        if not row.tracked
        and _under(row.path, retrieved)
        and not os.path.lexists(workdir / row.path)
        and (project.path is not None or not tier_object(tier, row.hash).exists())
    ]


def spend_requests(requests: Sequence[StorePublishRequest]) -> None:
    """Delete the requests a publish covered and mark their runs published."""
    run_ids = [r.run_id for r in requests if r.run_id is not None]
    with new_session() as db:
        db.query(StorePublishRequest).filter(
            StorePublishRequest.id.in_([r.id for r in requests])
        ).delete(synchronize_session=False)
        if run_ids:
            db.execute(update(Run).where(Run.id.in_(run_ids)).values(published=True))
        db.commit()


def _publish(
    project_id: uuid.UUID,
    workdir: Path,
    producer: Producer,
    held: Sequence[str],
    *,
    history_ref: str | None,
) -> PublishResult:
    """Publish `workdir`, a `history_ref` marking a registered folder.

    A registered folder keeps every absent retrieved row, a provisioned one those
    whose blob the tier lacks, as materialise left them absent: a retrieved row
    deleted from disk otherwise leaves the snapshot.
    """
    store = HubStore(
        new_session, durable_tier(), project_id, producer.run_id, held=held
    )
    tier = Path(tier_root(str(store_dir())))
    base = store.snapshot(_marker_version(workdir))
    keep_absent: Sequence[str] = held
    git_base = None
    if history_ref is None:
        with new_session() as db:
            git_base = snapshots.template_git_base(db, project_id)
        keep_absent = [
            f.path
            for f in (base.files if base is not None else [])
            if _under(f.path, held) and not tier_object(tier, f.hash).exists()
        ]
    return publish(
        workdir,
        tier,
        store,
        base=base,
        producer=producer,
        exclude=settings.store.exclude_patterns,
        keep_absent=keep_absent,
        held=held,
        refused=_marker_held(workdir),
        git_base=git_base,
        history_ref=history_ref,
        reading=history_lock(project_id),
    )


# The first key of the two-int advisory locks.
_WORKDIR_NAMESPACE = 0x70797073  # "pyps"
_HISTORY_NAMESPACE = 0x70796869  # "pyhi"


def workdir_lock(project_id: uuid.UUID) -> AbstractContextManager[None]:
    """Serialise the publishes, fills and rebuilds of one project across processes.

    A publish holds it through its uploads and a rebuild through its downloads, so
    what must not wait for the network takes `history_lock` alone.
    """
    return _project_lock(project_id, _WORKDIR_NAMESPACE, f"{project_id}.lock")


def history_lock(project_id: uuid.UUID) -> AbstractContextManager[None]:
    """Serialise the commits of one project with what reads or rewrites its workdir.

    Taken inside `workdir_lock` by a caller that needs both.
    """
    return _project_lock(project_id, _HISTORY_NAMESPACE, f"{project_id}.history.lock")


@contextlib.contextmanager
def _project_lock(
    project_id: uuid.UUID, namespace: int, file_name: str
) -> Generator[None]:
    engine = get_engine()
    if engine.dialect.name != "postgresql":
        lock_dir = workdir_locks_dir()
        lock_dir.mkdir(parents=True, exist_ok=True)
        with (lock_dir / file_name).open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)
        return
    key = int.from_bytes(project_id.bytes[:4], "big", signed=True)
    params = {"ns": namespace, "key": key}
    with engine.connect() as conn:
        conn.execute(text("SELECT pg_advisory_lock(:ns, :key)"), params)
        try:
            yield
        finally:
            # A failed unlock must not hide the body's error, a dead connection drops
            # the lock anyway.
            with contextlib.suppress(Exception):
                conn.rollback()
                conn.execute(text("SELECT pg_advisory_unlock(:ns, :key)"), params)
                conn.commit()


def _marker_version(workdir: Path) -> int | None:
    try:
        version = json.loads(snapshot_marker(workdir).read_text())["version"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return version if isinstance(version, int) else None


def _marker_held(workdir: Path) -> list[str]:
    """Return the paths of the marker's version that materialise could not restore."""
    try:
        held = json.loads(snapshot_marker(workdir).read_text()).get("held", [])
    except (OSError, ValueError, AttributeError):
        return []
    return [p for p in held if isinstance(p, str)] if isinstance(held, list) else []


def _write_marker(workdir: Path, version: int, held: Sequence[str] = ()) -> None:
    """Record that the workdir holds snapshot `version`, as materialise does.

    The `held` paths it could not restore are left out.
    """
    path = snapshot_marker(workdir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    data: dict[str, Any] = {"version": version}
    if held:
        data["held"] = sorted(held)
    tmp.write_text(json.dumps(data))
    tmp.replace(path)


def _has_dangling(workdir: Path, retrieved: Sequence[str]) -> bool:
    """Return whether the walk state holds a linked row missing from the hub's tier.

    That is a row whose blob is not in the hub's tier. Retrieved rows are left
    out, which stay dangling until the cluster's files arrive.
    """
    tier = Path(tier_root(str(store_dir())))
    _written, entries = load_state(workdir)
    return any(
        len(entry) == _LINK_ENTRY
        and not _under(path, retrieved)
        and not tier_object(tier, entry[3]).exists()
        for path, entry in entries.items()
    )


def ensure_current(
    project_id: uuid.UUID,
    *,
    progress: Callable[[int, int], None] | None = None,
    own_run: uuid.UUID | None = None,
    eager: bool = False,
) -> Materialised | None:
    """Bring the workdir to the project's current snapshot when it is cold or stale.

    Otherwise return None.

    Linked rows of `store.lazy_min_bytes` or more stay dangling links unless `eager`,
    which also fills them when the workdir is already current. That fill only
    writes the hub's tier and never touches the tree.
    """
    done, _held = sync_to_snapshot(
        project_id, progress=progress, own_run=own_run, eager=eager
    )
    return done


def sync_to_snapshot(
    project_id: uuid.UUID,
    *,
    progress: Callable[[int, int], None] | None = None,
    own_run: uuid.UUID | None = None,
    eager: bool = False,
    started_only: bool = False,
) -> tuple[Materialised | None, bool]:
    """Run `ensure_current`, also reporting whether the sync was held.

    A hold comes from another live run or a pending publish, with the workdir
    below the snapshot.
    """
    with new_session() as db:
        project = db.get(Project, project_id)
        if project is None or project.snapshot_version is None:
            return None, False
        version = project.snapshot_version
        workdir = project_dir(project)
        # Without a bucket the cluster delivers retrieved rows, so they may dangle.
        retrieved = () if settings.store_bucket_enabled else retrieved_rows(project)
        unfinished = is_half_rebuilt(project)
    if (
        _marker_version(workdir) == version
        and not unfinished
        and not (eager and _has_dangling(workdir, retrieved))
    ):
        return None, False
    with workdir_lock(project_id):
        done, held = _materialise_locked(
            project_id,
            durable_tier(),
            workdir,
            progress,
            own_run,
            eager=eager,
            started_only=started_only,
        )
    if done is not None:
        logger.info(
            "Materialised snapshot %s",
            _marker_version(workdir),
            extra={"project_id": str(project_id), "fetched": done.fetched},
        )
    return done, held


@dataclass(frozen=True)
class SyncPlan:
    """What a workdir sync does: skip, fill only the tier, or materialise."""

    action: Literal["skip", "fill_tier", "materialise"]
    # A hold left the workdir below the snapshot.
    held: bool
    # A registered project keeps its local files and git state and gets no link.
    copies_only: bool = False
    # Retrieved rows may stay absent or dangling.
    retrieved_optional: bool = False
    # Retrieved rows become links, and small other rows are copied.
    retrieved_lazy: bool = False


def plan_sync(  # noqa: PLR0913 keyword-only facts of one pure decision
    *,
    marker: int | None,
    version: int,
    eager: bool,
    busy: bool,
    pending: bool,
    workdir_exists: bool,
    registered: bool,
    bucket_enabled: bool,
) -> SyncPlan:
    """Decide a workdir sync.

    `busy` means another live run, `pending` an open publish request.
    """
    if marker is not None and (marker > version or (marker == version and not eager)):
        return SyncPlan("skip", held=False)
    hold = busy or (pending and workdir_exists)
    held = hold and (marker is None or marker < version)
    if hold and not eager:
        return SyncPlan("skip", held=held)
    if hold or marker == version:
        return SyncPlan("fill_tier", held=held, retrieved_optional=not bucket_enabled)
    cluster_delivers = not bucket_enabled and not registered
    return SyncPlan(
        "materialise",
        held=False,
        copies_only=registered,
        retrieved_optional=cluster_delivers,
        retrieved_lazy=cluster_delivers,
    )


@dataclass(frozen=True)
class _Sync:
    """A sync plan with the project facts it was made from."""

    plan: SyncPlan
    version: int
    retrieved: Sequence[str]
    # Unpublished files and those edited since the last walk stay.
    keep_edits: bool


def _sync_now(
    project_id: uuid.UUID,
    workdir: Path,
    *,
    own_run: uuid.UUID | None,
    eager: bool,
    started_only: bool,
    filling: bool,
) -> _Sync | None:
    """Plan the sync as the project stands now, None for one without a snapshot."""
    with new_session() as db:
        project = db.get(Project, project_id)
        if project is None or project.snapshot_version is None:
            return None
        unfinished = is_half_rebuilt(project)
        keep_edits = filling or unfinished
        if started_only:
            busy = _started_run(db, project_id, own_run) is not None
        else:
            live = live_run(db, project)
            busy = live is not None and live.id != own_run
        pending = db.scalar(
            select(StorePublishRequest.id)
            .where(StorePublishRequest.project_id == project_id)
            .limit(1)
        )
        plan = plan_sync(
            marker=None if unfinished else _marker_version(workdir),
            version=project.snapshot_version,
            eager=eager,
            busy=busy,
            pending=pending is not None and not keep_edits,
            workdir_exists=workdir.is_dir(),
            registered=project.path is not None,
            bucket_enabled=settings.store_bucket_enabled,
        )
        return _Sync(
            plan, project.snapshot_version, retrieved_rows(project), keep_edits
        )


def _materialise_locked(  # noqa: PLR0913 the options are keyword-only
    project_id: uuid.UUID,
    tier: BlobTier,
    workdir: Path,
    progress: Callable[[int, int], None] | None,
    own_run: uuid.UUID | None,
    *,
    eager: bool = False,
    started_only: bool = False,
    filling: bool = False,
) -> tuple[Materialised | None, bool]:
    """Materialise under the workdir lock.

    The flag is whether a hold left the workdir below the snapshot. `filling` is the
    fill of a template source: no publish request holds it, and every path that is
    unpublished or edited since the last walk stays for a later publish. A rebuild
    that stopped halfway is finished the same way, whatever version is recorded.

    The history lock is taken here, and only once the blobs are in the tier, so no
    commit waits for the download.
    """

    def now() -> _Sync | None:
        return _sync_now(
            project_id,
            workdir,
            own_run=own_run,
            eager=eager,
            started_only=started_only,
            filling=filling,
        )

    store = HubStore(new_session, tier, project_id)
    sync = now()
    fetched = 0
    if sync is not None and sync.plan.action == "materialise":
        found = _rows_to_place(store, sync, eager=eager)
        if found is None:
            return None, False
        fetched = prefetch(
            found[0],
            workdir,
            Path(tier_root(str(store_dir()))),
            store,
            progress=progress,
            **found[1],
        )
        with history_lock(project_id):
            # A commit made during the download holds the rebuild by its request.
            sync = now()
            if sync is not None and sync.plan.action == "materialise":
                done = _rebuild(project_id, store, workdir, sync, eager=eager)
                if done is None:
                    return None, False
                return replace(done, fetched=done.fetched + fetched), False
    if sync is None:
        return None, False
    if sync.plan.action == "fill_tier":
        # The tree must not be relinked, so only the tier is filled: a current tree
        # may hold an unpublished edit, and its links resolve once their blobs land.
        # Without a bucket a retrieved row may stay dangling, any other miss raises.
        retrieved = sync.retrieved
        fetched += fetch_lazy(
            workdir,
            Path(tier_root(str(store_dir()))),
            store,
            optional=(lambda path: _under(path, retrieved))
            if sync.plan.retrieved_optional
            else None,
        )
        return (Materialised(0, 0, fetched) if fetched else None), sync.plan.held
    return None, sync.plan.held


def _rows_to_place(
    store: HubStore, sync: _Sync, *, eager: bool
) -> tuple[Snapshot, dict[str, Any]] | None:
    """Return the snapshot to place and how, None when it is gone."""
    snap = store.snapshot(sync.version)
    if snap is None:
        return None
    plan, retrieved = sync.plan, sync.retrieved
    min_bytes = settings.store.lazy_min_bytes
    lazy: Callable[[FileRow], bool] | None
    copy_if: Callable[[FileRow], bool] | None
    optional: Callable[[FileRow], bool] | None
    if plan.copies_only:
        objects = Path(tier_root(str(store_dir())))
        # A registered folder holds copies only and its git state is the user's.
        snap = Snapshot(
            replace(snap.header, bundle_hash=None, tracked_links={}),
            [
                row
                for row in snap.files
                if not (
                    _under(row.path, retrieved)
                    and not tier_object(objects, row.hash).exists()
                )
            ],
        )
        lazy, copy_if, optional = None, _always, None
    else:
        lazy = _lazy(retrieved if plan.retrieved_lazy else (), min_bytes, eager=eager)
        copy_if = _copy_small(retrieved, min_bytes) if plan.retrieved_lazy else None
        # A retrieved row the cluster never delivered stays absent, an executable one
        # included: it is copied, so its missing blob would otherwise fail the fetch.
        optional = _retrieved_rows(retrieved) if plan.retrieved_optional else None
    return snap, {
        "lazy": lazy,
        "copy_if": copy_if,
        "optional": optional,
        "keep_local": plan.copies_only or sync.keep_edits,
    }


def _rebuild(
    project_id: uuid.UUID,
    store: HubStore,
    workdir: Path,
    sync: _Sync,
    *,
    eager: bool,
) -> Materialised | None:
    """Bring the tree to the snapshot under both locks, None when that is gone."""
    found = _rows_to_place(store, sync, eager=eager)
    if found is None:
        return None
    snap, rules = found
    rebuilding = rebuild_marker(workdir)
    rebuilding.parent.mkdir(parents=True, exist_ok=True)
    rebuilding.touch()
    prune: Literal["all", "known", "none"] = "known" if sync.keep_edits else "all"
    done = materialise(
        snap,
        workdir,
        Path(tier_root(str(store_dir()))),
        store,
        prune="none" if sync.plan.copies_only else prune,
        **rules,
    )
    # The rest of the snapshot is in place, so the marker moves on, naming the refused
    # paths for the publish to hold instead of reading them as deleted.
    if done.refused:
        _write_marker(workdir, sync.version, done.refused)
    if not sync.plan.copies_only:
        with new_session() as db:
            project = db.get(Project, project_id)
            if project is not None:
                git.note_unrestored_links(
                    project, {e.path: e.target for e in snap.entries if e.target}
                )
    rebuilding.unlink(missing_ok=True)
    return done


def publish_waits_for_run(db: Session, project: Project) -> bool:
    """Whether the `publish` job must step aside for a run on the project.

    A live run makes it wait, except a queued one an open `proposal` job holds
    back: that proposal waits for this publish, so waiting on the run deadlocks.
    """
    proposal_open = db.scalar(
        select(Job.id)
        .where(
            Job.kind == "proposal",
            Job.group_key == f"project:{project.id}",
            Job.done_at.is_(None),
        )
        .limit(1)
    )
    if proposal_open is not None:
        return _started_run(db, project.id, None) is not None
    return live_run(db, project) is not None


def _started_run(
    db: Session, project_id: uuid.UUID, own_run: uuid.UUID | None
) -> uuid.UUID | None:
    """Another run on the project, RUNNING or QUEUED with its run job claimed."""
    claimed = (
        select(Job.id)
        .where(
            Job.kind == "run",
            Job.ref_id == Run.id,
            Job.claimed_by.is_not(None),
            Job.done_at.is_(None),
        )
        .exists()
    )
    return db.scalar(
        select(Run.id)
        .where(
            Run.project_id == project_id,
            Run.id != own_run if own_run is not None else true(),
            or_(
                Run.status == RunStatus.RUNNING,
                and_(Run.status == RunStatus.QUEUED, claimed),
            ),
        )
        .limit(1)
    )


def _retrieved_rows(retrieved: Sequence[str]) -> Callable[[FileRow], bool]:
    def optional(row: FileRow) -> bool:
        return _under(row.path, retrieved)

    return optional


def _always(_row: FileRow) -> bool:
    return True


def _copy_small(retrieved: Sequence[str], min_bytes: int) -> Callable[[FileRow], bool]:
    def copy(row: FileRow) -> bool:
        return row.size < min_bytes and not _under(row.path, retrieved)

    return copy


def _lazy(
    retrieved: Sequence[str], min_bytes: int, *, eager: bool
) -> Callable[[FileRow], bool]:
    def lazy(row: FileRow) -> bool:
        return _under(row.path, retrieved) or (not eager and row.size >= min_bytes)

    return lazy


def materialise_all() -> int:
    """Bring every provisioned project's workdir current, logging failures.

    Count the rebuilt ones.
    """
    with new_session() as db:
        ids = list(
            db.scalars(
                select(Project.id).where(
                    Project.snapshot_version.is_not(None),
                    Project.id.not_in(template_holder_ids()),
                )
            )
        )
    rebuilt = 0
    for project_id in ids:
        try:
            rebuilt += ensure_current(project_id) is not None
        except Exception:
            logger.exception(
                "Materialising at boot failed", extra={"project_id": str(project_id)}
            )
    return rebuilt
