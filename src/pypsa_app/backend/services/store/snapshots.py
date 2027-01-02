"""Snapshots: versioned file sets of a project's workdir, held as pointer rows."""

import contextlib
import uuid
from collections import defaultdict, deque
from collections.abc import Callable, Generator, Mapping, Sequence
from typing import Any

from pydantic import ValidationError
from sqlalchemy import Row, Select, func, select, update
from sqlalchemy.orm import InstrumentedAttribute, Session
from sqlalchemy.sql.expression import ColumnElement

from pypsa_app.backend.bucket.client import Bucket, BucketUnavailableError
from pypsa_app.backend.database import str_position
from pypsa_app.backend.errors import (
    ForbiddenError,
    NotFoundError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.models import (
    Project,
    Run,
    RunDelivery,
    RunStatus,
    SnapshotCause,
    SnapshotEntryKind,
    StoreNamespace,
    StorePointer,
    StoreSnapshot,
    StoreSnapshotEntry,
    StoreTier,
    WorkflowTemplate,
)
from pypsa_app.backend.schemas.store import (
    MAX_SNAPSHOT_FILES,
    SnapshotEntry,
    SnapshotFile,
    SnapshotPublish,
    SnapshotPublished,
    SnapshotResponse,
)
from pypsa_app.backend.services.store import index
from pypsa_app.backend.services.store.paths import (
    MAX_HOPS,
    LinkIndex,
    PathIndex,
    rows_below,
)
from pypsa_app.backend.services.store.pending import claim_digests, clear_pending
from pypsa_app.backend.services.store.tier import BlobTier
from pypsa_app.backend.services.store.verify_evidence import record_proposal_evidence
from runner.plugin.pypsa_app_snapshot import (
    GitBase,
    beneath_link,
    climbs_after_name,
    link_destination,
    link_inside,
    path_problem,
)

_Row = SnapshotFile | SnapshotEntry
_RowKey = tuple[str, str, str | int | None, str | int | None, int | None, int | None]
_ContentKey = tuple[str, str | None, int | None, str | None]


def _check_path(path: str) -> None:
    problem = path_problem(path)
    if problem is not None:
        msg = f"{problem} snapshot path {path!r}"
        raise UnprocessableError(msg)


def _check_link_target(path: str, target: str) -> None:
    if (
        target.startswith("/")
        or "\\" in target
        or "\0" in target
        or climbs_after_name(target)
    ):
        msg = f"invalid link target {target!r} for {path!r}"
        raise UnprocessableError(msg)
    # A link replaces nothing at its target, so a folder holding an excluded path is
    # a valid one; only the excluded path itself and what lies under it are not.
    if link_destination(path, target) is None:
        msg = f"link {path!r} targets {target!r}, outside the project or excluded"
        raise UnprocessableError(msg)


@contextlib.contextmanager
def refusing_invalid_publish() -> Generator[None]:
    """Refuse a publish body built in-process the way the route refuses a sent one."""
    try:
        yield
    except ValidationError as exc:
        # Not str(exc), which echoes the rejected input.
        error = exc.errors()[0]
        # A refusal of an entry as a whole has an empty location.
        where = "".join(f" {part}" for part in error["loc"][:1])
        msg = f"invalid snapshot{where}: {error['msg']}"
        raise UnprocessableError(msg) from exc


def _check_count(count: int) -> None:
    if count > MAX_SNAPSHOT_FILES:
        msg = f"a snapshot holds at most {MAX_SNAPSHOT_FILES} files"
        raise UnprocessableError(msg)


def _check_body_counts(body: SnapshotPublish) -> None:
    """Refuse an oversized body before it costs a path walk or the project lock."""
    _check_count(len(body.files) + len(body.entries))
    _check_count(len(body.held))


def _check_files(files: list[SnapshotFile], entries: list[SnapshotEntry]) -> None:
    paths = [f.path for f in files] + [e.path for e in entries]
    if len(set(paths)) != len(paths):
        msg = "duplicate paths"
        raise UnprocessableError(msg)
    for path in paths:
        _check_path(path)
    # A restore writes a row beneath a file or link through it.
    leaves = {f.path for f in files} | {e.path for e in entries if e.kind == "link"}
    above_leaf = PathIndex(leaves)
    for path in paths:
        if above_leaf.above(path) is not None:
            msg = f"snapshot path {path!r} lies beneath a file or link"
            raise UnprocessableError(msg)
    for e in entries:
        if e.target is not None:
            _check_link_target(e.path, e.target)


def _check_tracked_links(links: dict[str, str]) -> None:
    for path, target in links.items():
        _check_path(path)
        if not link_inside(path, target):
            msg = (
                f"tracked link {path!r} targets {target!r}, outside the project "
                "or excluded"
            )
            raise UnprocessableError(msg)
        if beneath_link(path, links):
            msg = f"tracked link {path!r} lies beneath another tracked link"
            raise UnprocessableError(msg)


def _check_blobs(
    db: Session,
    tier: BlobTier,
    files: Sequence[SnapshotFile | index.IndexFile],
    bundle_hash: str | None,
    site_held: Mapping[str, int] = {},
) -> None:
    bad = []
    try:
        named = [*(f.hash for f in files), bundle_hash]
        # A blob the site holds at the row's size needs no head, but is still claimed.
        check = {f.hash for f in files if site_held.get(f.hash) != f.size}
        if bundle_hash is not None:
            check.add(bundle_hash)
        if isinstance(tier, Bucket):
            # Claims the blobs from the collector in the committing transaction.
            stored = claim_digests(db, tier, named, check=check)
        else:
            stored = {d: tier.head_blob(d) for d in sorted(check)}
        bad = [
            f.path for f in files if stored.get(f.hash, site_held.get(f.hash)) != f.size
        ]
        bundle_missing = bundle_hash is not None and stored[bundle_hash] is None
    except BucketUnavailableError as exc:
        msg = "the store is unavailable"
        raise UnavailableError(msg) from exc
    if bad:
        msg = f"the store lacks these blobs at the stated size: {sorted(bad)}"
        raise UnprocessableError(msg)
    if bundle_missing:
        msg = f"the store lacks the bundle blob: {bundle_hash}"
        raise UnprocessableError(msg)


def _key(r: _Row) -> _RowKey:
    if isinstance(r, SnapshotFile):
        return (r.path, "file", r.hash, r.size, r.mtime_ns, r.mode)
    return (r.path, r.kind, r.target, None, r.mtime_ns, r.mode)


def _flagged_key(r: _Row) -> tuple[object, ...]:
    """`_key` with whether HEAD tracks a file, a folder or link without its mtime."""
    if isinstance(r, SnapshotFile):
        return (*_key(r), r.tracked)
    return (r.path, r.kind, r.mode, r.target)


def _content(r: _Row | None) -> _ContentKey | None:
    """Return what a row holds, without its mtime."""
    if r is None:
        return None
    if isinstance(r, SnapshotFile):
        return ("file", r.hash, r.mode, None)
    return (r.kind, None, r.mode, r.target)


def _flag_tracked(
    rows: dict[str, _Row], tracked: set[str], held: Sequence[str] = ()
) -> dict[str, _Row]:
    """Flag each file of `rows` by `tracked`, but leave those at or under `held`."""
    held_set = set(held)
    above_held = PathIndex(held_set)
    return {
        path: row.model_copy(update={"tracked": path in tracked})
        if isinstance(row, SnapshotFile) and not _is_held(path, held_set, above_held)
        else row
        for path, row in rows.items()
    }


def _is_held(path: str, held: set[str], above_held: PathIndex) -> bool:
    return path in held or above_held.above(path) is not None


def _header(db: Session, project_id: uuid.UUID, version: int) -> StoreSnapshot | None:
    return db.scalar(
        select(StoreSnapshot).where(
            StoreSnapshot.project_id == project_id, StoreSnapshot.version == version
        )
    )


def _rows(db: Session, snapshot: StoreSnapshot) -> list[SnapshotFile]:
    rows = db.scalars(
        select(StorePointer)
        .where(
            StorePointer.namespace == StoreNamespace.SNAPSHOT,
            StorePointer.snapshot_id == snapshot.id,
        )
        .order_by(StorePointer.key)
    )
    return [
        SnapshotFile(
            path=r.key,
            hash=r.hash,
            size=r.size,
            mtime_ns=r.mtime_ns,
            mode=r.mode,
            tracked=r.tracked,
        )
        for r in rows
    ]


def _entries(db: Session, snapshot: StoreSnapshot) -> list[SnapshotEntry]:
    rows = db.scalars(
        select(StoreSnapshotEntry)
        .where(StoreSnapshotEntry.snapshot_id == snapshot.id)
        .order_by(StoreSnapshotEntry.path)
    )
    return [
        SnapshotEntry(
            path=r.path,
            kind=r.kind.value,
            target=r.target,
            mtime_ns=r.mtime_ns,
            mode=r.mode,
        )
        for r in rows
    ]


def _all_rows(db: Session, snapshot: StoreSnapshot) -> dict[str, _Row]:
    rows: dict[str, _Row] = {f.path: f for f in _rows(db, snapshot)}
    rows.update({e.path: e for e in _entries(db, snapshot)})
    return rows


def _proposed(body: SnapshotPublish) -> list[_Row]:
    return [*body.files, *body.entries]


def _publish_index(
    tier: BlobTier,
    snapshot: StoreSnapshot,
    files: list[SnapshotFile],
    entries: list[SnapshotEntry],
) -> None:
    header = {
        "project_id": str(snapshot.project_id),
        "version": snapshot.version,
        "bundle_hash": snapshot.bundle_hash,
        "refs_digest": snapshot.refs_digest,
        "origin_url": snapshot.origin_url,
        "pinned_ref": snapshot.pinned_ref,
        "git_sha": snapshot.git_sha,
        "tracked_links": snapshot.tracked_links,
        "base_version": snapshot.base_version,
        "run_id": None if snapshot.run_id is None else str(snapshot.run_id),
        "cause": snapshot.cause.value,
        "created_at": snapshot.created_at.isoformat(),
    }
    try:
        index.write_snapshot_index(
            tier,
            header,
            [f.model_dump() for f in files],
            [e.model_dump() for e in entries],
        )
    except BucketUnavailableError as exc:
        msg = "the store is unreachable"
        raise UnavailableError(msg) from exc


def lock_project(db: Session, project_id: uuid.UUID) -> Project:
    """Lock the project row and return it with its columns re-read."""
    project = db.scalar(
        select(Project)
        .where(Project.id == project_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if project is None:
        msg = "Project not found"
        raise NotFoundError(msg)
    return project


def adopt_template(
    db: Session, tier: BlobTier, project_id: uuid.UUID, template: WorkflowTemplate
) -> int:
    """Write the project's next snapshot as the template's, under its own rows.

    The project's current files and entries win a clash, and the git state stays the
    template's. Return the new version.
    """
    project = lock_project(db, project_id)
    source = (
        _header(db, template.project_id, template.version)
        if template.version is not None
        else None
    )
    if source is None:
        msg = "The template snapshot is missing"
        raise NotFoundError(msg)
    current = project.snapshot_version or 0
    latest = _header(db, project_id, current) if current else None
    rows = _all_rows(db, source)
    tracked = {
        path for path, r in rows.items() if isinstance(r, SnapshotFile) and r.tracked
    }
    if latest is not None:
        own = _all_rows(db, latest)
        rows.update(own)
        _resolve_subtrees(rows, set(own), set())
    rows = _flag_tracked(rows, tracked)
    files = [r for r in rows.values() if isinstance(r, SnapshotFile)]
    entries = [r for r in rows.values() if isinstance(r, SnapshotEntry)]
    _check_files(files, entries)
    _check_count(len(rows))
    version = current + 1
    body = SnapshotPublish(
        base_version=current,
        cause="template",
        bundle_hash=source.bundle_hash,
        refs_digest=source.refs_digest,
        origin_url=source.origin_url,
        pinned_ref=source.pinned_ref,
        git_sha=source.git_sha,
        tracked_links=source.tracked_links,
        files=files,
    )
    _write_snapshot(
        db,
        tier,
        project,
        body,
        git=body,
        files=files,
        entries=entries,
        version=version,
        base_version=current,
        delivery=None,
        # Both snapshots committed these rows, so their blobs were checked then.
        site_held=_kept_blobs(rows, rows),
    )
    return version


def _write_snapshot(  # noqa: PLR0913 one writer for both commit paths
    db: Session,
    tier: BlobTier,
    project: Project,
    body: SnapshotPublish,
    *,
    git: "SnapshotPublish | StoreSnapshot",
    files: list[SnapshotFile],
    entries: list[SnapshotEntry],
    version: int,
    base_version: int,
    delivery: uuid.UUID | None,
    site_held: Mapping[str, int] = {},
    conflicts: list[str] | None = None,
) -> None:
    """Insert ``version`` with ``files`` and ``entries``.

    Point the project at it, flag ``delivery`` delivered and write the index.
    """
    _check_blobs(db, tier, files, git.bundle_hash, site_held)
    snapshot = StoreSnapshot(
        project_id=project.id,
        version=version,
        base_version=base_version,
        bundle_hash=git.bundle_hash,
        refs_digest=git.refs_digest,
        origin_url=git.origin_url,
        pinned_ref=git.pinned_ref,
        git_sha=git.git_sha,
        tracked_links=git.tracked_links,
        run_id=body.run_id,
        cause=SnapshotCause(body.cause),
        conflicts=conflicts or [],
    )
    db.add(snapshot)
    db.flush()
    db.add_all(
        StorePointer(
            tier=StoreTier.PUBLIC,
            namespace=StoreNamespace.SNAPSHOT,
            snapshot_id=snapshot.id,
            key=f.path,
            hash=f.hash,
            size=f.size,
            mtime_ns=f.mtime_ns,
            mode=f.mode,
            tracked=f.tracked,
            producer_run_id=body.run_id,
        )
        for f in files
    )
    db.add_all(
        StoreSnapshotEntry(
            snapshot_id=snapshot.id,
            path=e.path,
            kind=SnapshotEntryKind(e.kind),
            target=e.target,
            mtime_ns=e.mtime_ns,
            mode=e.mode,
        )
        for e in entries
    )
    project.snapshot_version = version
    _mark_published(db, project.id, delivery, conflicts or [])
    # The bundle's size is not on record.
    bundle = {git.bundle_hash: None} if git.bundle_hash else {}
    clear_pending(db, tier, bundle | {f.hash: f.size for f in files}, body.run_id)
    try:
        db.flush()
        _publish_index(tier, snapshot, files, entries)
        db.commit()
    except UnavailableError:
        db.rollback()
        raise


def _mark_published(
    db: Session,
    project_id: uuid.UUID,
    run_id: uuid.UUID | None,
    conflicts: list[str],
) -> None:
    """Flag ``run_id`` delivered and keep its ``conflicts``.

    Only when it belongs to ``project_id``.
    """
    if run_id is None:
        return
    db.execute(
        update(Run)
        .where(Run.id == run_id, Run.project_id == project_id)
        .values(delivery=RunDelivery.DONE, publish_conflicts=conflicts)
    )


def _merge(
    base: dict[str, _Row],
    current: dict[str, _Row],
    proposal: dict[str, _Row],
) -> tuple[dict[str, _Row], list[str]]:
    """Per path: what the proposal changed wins, the rest follows the hub.

    Also returns the sorted paths where the proposal overwrote, or a deletion
    yielded to, a different change of the hub.
    """

    def same(a: _Row | None, b: _Row | None) -> bool:
        # A restore gives folders and links a fresh mtime, so theirs is no change.
        if isinstance(a, SnapshotEntry) and isinstance(b, SnapshotEntry):
            return _content(a) == _content(b)
        return (a is None) == (b is None) and (
            a is None or b is None or _key(a) == _key(b)
        )

    merged: dict[str, _Row] = {}
    conflicts: set[str] = set()
    from_run: set[str] = set()
    for path in base.keys() | current.keys() | proposal.keys():
        b, c, p = base.get(path), current.get(path), proposal.get(path)
        if p is not None and not same(p, b):
            row: _Row | None = p
            from_run.add(path)
            hub_changed = _content(c) != _content(b) and _content(c) != _content(p)
        elif p is None and b is not None and _content(c) == _content(b):
            row = None
            hub_changed = False
        else:
            row = c
            hub_changed = p is None and b is not None and c is not None
        if hub_changed:
            conflicts.add(path)
        if row is not None:
            merged[path] = row
    _resolve_subtrees(merged, from_run, conflicts)
    # A folder holding a merged path is no longer empty.
    paths = sorted(merged)
    merged = {
        path: row
        for path, row in merged.items()
        if not (_is_dir(row) and rows_below(paths, path))
    }
    _drop_dangling(merged, conflicts)
    return merged, sorted(conflicts)


def _check_held(held: list[str]) -> None:
    for path in held:
        _check_path(path)


def _hold(
    proposal: dict[str, _Row],
    base: dict[str, _Row],
    held: list[str],
) -> tuple[dict[str, _Row], dict[str, _Row]]:
    """Return `proposal` with the base's rows at and under each held path.

    The rows stand in place of its own, so the merge reads those paths as unchanged by
    the run, and those rows.

    A proposed file or link above a held row yields to it, as the held subtree is
    the hub's, and the composed tree is checked again.
    """
    if not held:
        return proposal, {}
    held_set = set(held)
    above_held = PathIndex(held_set)
    from_base = {
        path: row for path, row in base.items() if _is_held(path, held_set, above_held)
    }
    held_paths = sorted(from_base)
    kept = {
        path: row
        for path, row in proposal.items()
        if not _is_held(path, held_set, above_held)
        and (_is_dir(row) or not rows_below(held_paths, path))
    }
    rows = kept | from_base
    _check_files(
        [r for r in rows.values() if isinstance(r, SnapshotFile)],
        [r for r in rows.values() if isinstance(r, SnapshotEntry)],
    )
    return rows, from_base


def _kept_blobs(rows: dict[str, _Row], earlier: dict[str, _Row]) -> dict[str, int]:
    """Return the blobs of the `earlier` rows that `rows` keeps at their path.

    An earlier snapshot committed them, so their blobs were checked then.
    """
    return {
        f.hash: f.size
        for path, f in rows.items()
        if isinstance(f, SnapshotFile) and earlier.get(path) is f
    }


def _drop_dangling(merged: dict[str, _Row], conflicts: set[str]) -> None:
    """Drop links whose destination the merge left out, and list them."""
    targets = {
        path: row.target or ""
        for path, row in merged.items()
        if isinstance(row, SnapshotEntry) and row.kind == "link"
    }
    if not targets:
        return
    dangling, watch, below = _follow_links(merged, LinkIndex(targets))
    longest = max(map(len, below), default=0)
    queue = deque(dangling)
    while queue:
        path = queue.popleft()
        if path not in merged:
            continue
        del merged[path]
        conflicts.add(path)
        queue.extend(watch.get(path, ()))
        cut = path.find("/")
        while 0 <= cut <= longest:
            above = path[:cut]
            if above in below:
                below[above] -= 1
                if below[above] == 0:
                    queue.extend(watch.get(above, ()))
            cut = path.find("/", cut + 1)


def _follow_links(
    merged: dict[str, _Row], links: LinkIndex
) -> tuple[list[str], dict[str, list[str]], dict[str, int]]:
    """Resolve each link once against the rows of `merged`.

    Returns the links without a destination, the links that each followed link or
    final destination would break, and the count of rows beneath each final
    destination that is a folder.
    """
    paths = sorted(merged)
    dangling: list[str] = []
    watch: dict[str, list[str]] = defaultdict(list)
    below: dict[str, int] = {}
    for path, first in links.dests.items():
        dest = first
        watched: set[str] = set()
        for _ in range(MAX_HOPS):
            if dest is None:
                break
            link = links.above(dest)
            if link is None:
                watched.add(dest)
                if dest not in merged:
                    count = len(rows_below(paths, dest))
                    if count:
                        below[dest] = count
                    else:
                        dest = None
                break
            watched.add(link)
            dest = links.through(link, dest)
        # A loop still unresolved after the last hop is left to the reader.
        if dest is None:
            dangling.append(path)
        else:
            for key in watched:
                watch[key].append(path)
    return dangling, watch, below


def _resolve_subtrees(
    merged: dict[str, _Row], from_run: set[str], conflicts: set[str]
) -> None:
    """Keep one side where a file or link has rows beneath it, and list it.

    Each side's tree is valid alone, so a file or link with rows beneath it pairs
    one side's row with the other side's subtree. The run's side wins.
    """
    paths = sorted(merged)
    # Sorted, so the topmost leaf of a nest comes first.
    for leaf in [path for path in paths if not _is_dir(merged[path])]:
        if leaf not in merged:
            continue
        beneath = (paths[i] for i in rows_below(paths, leaf))
        left = (path for path in beneath if path in merged)
        first = next(left, None)
        if first is None:
            continue
        conflicts.add(leaf)
        if leaf in from_run:
            for path in [first, *left]:
                del merged[path]
        else:
            del merged[leaf]


def _is_dir(row: _Row) -> bool:
    return isinstance(row, SnapshotEntry) and row.kind == "dir"


def _write_merged(  # noqa: PLR0913 one writer for both commit paths
    db: Session,
    tier: BlobTier,
    project: Project,
    body: SnapshotPublish,
    git: "SnapshotPublish | StoreSnapshot",
    rows: list[_Row],
    *,
    base_version: int,
    delivery: uuid.UUID | None,
    site_held: Mapping[str, int] = {},
    conflicts: list[str],
) -> int:
    """Insert the next version with ``rows``, flag ``delivery`` and write the index."""
    version = (project.snapshot_version or 0) + 1
    _write_snapshot(
        db,
        tier,
        project,
        body,
        git=git,
        files=[r for r in rows if isinstance(r, SnapshotFile)],
        entries=[r for r in rows if isinstance(r, SnapshotEntry)],
        version=version,
        base_version=base_version,
        delivery=delivery,
        site_held=site_held,
        conflicts=conflicts,
    )
    return version


def _check_run_may_propose(
    db: Session, run_id: uuid.UUID, project_id: uuid.UUID
) -> None:
    """Refuse a run of another project.

    Also refuse one that is neither live nor waiting on its proposal.
    """
    run = db.get(Run, run_id)
    if run is None or not (
        run.status in (RunStatus.QUEUED, RunStatus.RUNNING)
        or run.delivery == RunDelivery.PENDING
    ):
        msg = "the run token's run is neither live nor pending publish"
        raise ForbiddenError(msg)
    if run.project_id != project_id:
        msg = "the run token belongs to another project"
        raise ForbiddenError(msg)


def _check_authority(body: SnapshotPublish, caller_run_id: uuid.UUID | None) -> None:
    """Refuse a run token speaking for any run but its own."""
    if caller_run_id is None:
        return
    if body.run_id != caller_run_id:
        msg = "the run token belongs to another run"
        raise ForbiddenError(msg)
    if body.cause != "run":
        msg = "a run token proposes with cause run"
        raise ForbiddenError(msg)


def _replay(
    db: Session,
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    *,
    base_version: int,
    current_version: int,
    delivery: uuid.UUID | None,
) -> SnapshotPublished | None:
    """Answer a proposal the run already settled.

    Answer by its version, or, when it wrote none, by the conflicts kept on the run row.

    A replay that wrote none answers ``merged`` when the hub moved past its base:
    the original answer while the hub stands still, and a merge once it has moved,
    so a publisher never takes the current version for its own tree.
    """
    snapshot = db.scalar(
        select(StoreSnapshot).where(
            StoreSnapshot.project_id == project_id, StoreSnapshot.run_id == run_id
        )
    )
    if snapshot is not None:
        if delivery is not None:
            _mark_published(db, project_id, delivery, list(snapshot.conflicts))
            db.commit()
        return SnapshotPublished(
            version=snapshot.version,
            written=False,
            merged=snapshot.base_version != snapshot.version - 1,
            conflicts=list(snapshot.conflicts),
        )
    run = db.scalar(select(Run).where(Run.id == run_id, Run.project_id == project_id))
    if (
        run is None
        or run.status in (RunStatus.QUEUED, RunStatus.RUNNING)
        or run.delivery != RunDelivery.DONE
        or run.publish_conflicts is None
    ):
        return None
    return SnapshotPublished(
        version=current_version,
        written=False,
        merged=base_version != current_version,
        conflicts=list(run.publish_conflicts),
    )


def _record_evidence(
    db: Session,
    caller_run_id: uuid.UUID | None,
    own: Mapping[str, _Row],
    held_rows: Mapping[str, _Row],
    *,
    version: int,
    replace: bool,
) -> None:
    """Record a run token's proposal as its run's verify evidence.

    Only the run's own rows that survive its held paths count: the hub's publish of
    a workdir run carries the shared tree, which is no evidence of that run.
    """
    if caller_run_id is None:
        return
    kept = [r for path, r in own.items() if path not in held_rows]
    record_proposal_evidence(
        db,
        caller_run_id,
        [r for r in kept if isinstance(r, SnapshotFile)],
        [r for r in kept if isinstance(r, SnapshotEntry)],
        version=version,
        replace=replace,
    )


def _git_side(
    body: SnapshotPublish,
    latest: StoreSnapshot | None,
    current_rows: dict[str, _Row],
    rows: dict[str, _Row],
    *,
    keep_latest: bool,
) -> tuple["SnapshotPublish | StoreSnapshot", dict[str, _Row]]:
    """Return a proposal's git state and `rows` flagged by that state."""
    source = current_rows.values() if keep_latest else body.files
    tracked = {f.path for f in source if isinstance(f, SnapshotFile) and f.tracked}
    rows = _flag_tracked(rows, tracked, body.held)
    if not keep_latest:
        return body, rows
    # Without a snapshot the run keeps empty git state, never the site's.
    empty = SnapshotPublish(base_version=0, cause="run", files=[])
    return latest or empty, rows


def commit_proposal(  # noqa: PLR0913 one publish, named by its parts
    db: Session,
    tier: BlobTier,
    project_id: uuid.UUID,
    body: SnapshotPublish,
    *,
    caller_run_id: uuid.UUID | None,
    acknowledge: bool,
    site_held: Mapping[str, int] = {},
    guard: Callable[[Session, Project], None] | None = None,
) -> SnapshotPublished:
    """Merge a site's proposal into the project's current snapshot by path ownership.

    Commit the result as the next version. A run's proposal (``caller_run_id``)
    keeps the latest git fields, not the body's.

    A replay of a run id that already has a version, and a merge that changes
    nothing, answer ``written=False``. ``body.run_id`` attributes the snapshot,
    while ``acknowledge`` also sets that run's ``delivery`` to done, on a replay
    too: set by the run's own token or the hub, never by a session. A run token
    proposes only for a live run or a terminal run whose ``delivery`` is pending.
    Its proposal records the run's verify evidence; a replay records none, a
    no-change retry at the same version keeps it, a no-change acknowledgement at a
    newer version or a written snapshot replaces it.

    ``guard`` runs under the project lock, ahead of any replay, and raises to refuse.
    """
    _check_body_counts(body)
    _check_files(body.files, body.entries)
    from_site = caller_run_id is not None
    if not from_site:
        _check_tracked_links(body.tracked_links)
    _check_held(body.held)
    project = lock_project(db, project_id)
    if guard is not None:
        guard(db, project)
    current_version = project.snapshot_version or 0
    base_version = body.base_version
    if base_version > current_version:
        msg = "base_version is ahead of the project's current version"
        raise UnprocessableError(msg)
    base_header = _header(db, project_id, base_version) if base_version else None
    if base_version and base_header is None:
        msg = "base_version names no snapshot"
        raise UnprocessableError(msg)
    _check_authority(body, caller_run_id)
    delivery = body.run_id if acknowledge else None

    if body.run_id is not None:
        # A replay records no evidence: its file list is not the acknowledged one.
        answer = _replay(
            db,
            project_id,
            body.run_id,
            base_version=base_version,
            current_version=current_version,
            delivery=delivery,
        )
        if answer is not None:
            return answer

    if caller_run_id is not None:
        _check_run_may_propose(db, caller_run_id, project_id)

    latest = _header(db, project_id, current_version) if current_version else None
    current_rows = {} if latest is None else _all_rows(db, latest)
    proposal: dict[str, _Row] = {f.path: f for f in _proposed(body)}
    conflicts: list[str] = []
    merged = base_version != current_version
    if not merged:
        rows, held_rows = _hold(proposal, current_rows, body.held)
        own = rows
    else:
        base_rows = {} if base_header is None else _all_rows(db, base_header)
        proposal, held_rows = _hold(proposal, base_rows, body.held)
        own = proposal
        rows, conflicts = _merge(base_rows, current_rows, proposal)
    keep_latest = from_site or (
        merged
        and latest is not None
        and (None if base_header is None else base_header.refs_digest)
        == body.refs_digest
    )
    site_held = {
        **site_held,
        **_kept_blobs(rows, held_rows),
        **_kept_blobs(rows, current_rows),
    }
    # Flagged ahead of the comparison below, as a site's rows carry no flag, and after
    # `_kept_blobs`, which tells a kept row by identity.
    git, rows = _git_side(body, latest, current_rows, rows, keep_latest=keep_latest)
    _check_count(len(rows))

    if latest is not None and (
        {_flagged_key(f) for f in rows.values()}
        == {_flagged_key(f) for f in current_rows.values()}
        and git.refs_digest == latest.refs_digest
        and git.bundle_hash == latest.bundle_hash
        and git.origin_url == latest.origin_url
        and git.pinned_ref == latest.pinned_ref
        and git.git_sha == latest.git_sha
    ):
        # A no-change retry keeps the evidence of an earlier acknowledgement at
        # this version; one against a newer version replaces it.
        _record_evidence(
            db, caller_run_id, own, held_rows, version=current_version, replace=False
        )
        _mark_published(db, project_id, delivery, conflicts)
        db.commit()
        return SnapshotPublished(
            version=current_version, written=False, merged=merged, conflicts=conflicts
        )

    # The snapshot this writes is the run's accepted output, so its evidence wins.
    _record_evidence(
        db, caller_run_id, own, held_rows, version=current_version + 1, replace=True
    )
    version = _write_merged(
        db,
        tier,
        project,
        body,
        git,
        sorted(rows.values(), key=lambda r: r.path),
        base_version=base_version,
        delivery=delivery,
        site_held=site_held,
        conflicts=conflicts,
    )
    return SnapshotPublished(
        version=version, written=True, merged=merged, conflicts=conflicts
    )


def template_git_base(db: Session, project_id: uuid.UUID) -> GitBase | None:
    """Return the template commit and bundle the project's own bundle builds on.

    None without a template, or while its published snapshot carries no git state.
    """
    row = db.execute(
        select(
            WorkflowTemplate.commit,
            StoreSnapshot.bundle_hash,
            StoreSnapshot.refs_digest,
        )
        .join(Project, Project.template_id == WorkflowTemplate.id)
        .join(
            StoreSnapshot,
            (StoreSnapshot.project_id == WorkflowTemplate.project_id)
            & (StoreSnapshot.version == WorkflowTemplate.version),
        )
        .where(Project.id == project_id)
    ).one_or_none()
    if row is None or row.bundle_hash is None or row.refs_digest is None:
        return None
    return GitBase(row.commit, row.bundle_hash, row.refs_digest)


def read_snapshot(
    db: Session, project_id: uuid.UUID, version: int | None
) -> SnapshotResponse:
    """Return a snapshot with its files, the current one when ``version`` is None."""
    if version is None:
        version = db.scalar(
            select(Project.snapshot_version).where(Project.id == project_id)
        )
    snapshot = None if version is None else _header(db, project_id, version)
    if snapshot is None:
        msg = "no such snapshot"
        raise NotFoundError(msg)
    base = template_git_base(db, project_id) if snapshot.bundle_hash else None
    return SnapshotResponse(
        project_id=project_id,
        version=snapshot.version,
        bundle_hash=snapshot.bundle_hash,
        base_bundle_hash=base.bundle_hash
        if base and base.bundle_hash != snapshot.bundle_hash
        else None,
        refs_digest=snapshot.refs_digest,
        origin_url=snapshot.origin_url,
        pinned_ref=snapshot.pinned_ref,
        git_sha=snapshot.git_sha,
        tracked_links=snapshot.tracked_links,
        base_version=snapshot.base_version,
        run_id=snapshot.run_id,
        cause=snapshot.cause.value,
        created_at=snapshot.created_at,
        files=_rows(db, snapshot),
        entries=_entries(db, snapshot),
    )


def current_commit(db: Session, project_id: uuid.UUID) -> str | None:
    """Return the current snapshot's commit, None before the first."""
    version = db.scalar(
        select(Project.snapshot_version).where(Project.id == project_id)
    )
    snapshot = None if version is None else _header(db, project_id, version)
    return None if snapshot is None else snapshot.git_sha


def snapshot_by_version(
    db: Session, project_id: uuid.UUID, version: int
) -> StoreSnapshot | None:
    return _header(db, project_id, version)


def run_snapshot(db: Session, run: Run) -> StoreSnapshot | None:
    """Return the newest snapshot the run produced, None when it has none."""
    return db.scalar(
        select(StoreSnapshot)
        .where(StoreSnapshot.run_id == run.id)
        .order_by(StoreSnapshot.version.desc())
        .limit(1)
    )


def snapshot_file(
    db: Session, snapshot_id: uuid.UUID, path: str
) -> StorePointer | None:
    """One file row of a snapshot, via `uq_store_pointers_snapshot_path`."""
    return db.scalar(
        select(StorePointer).where(
            StorePointer.namespace == StoreNamespace.SNAPSHOT,
            StorePointer.snapshot_id == snapshot_id,
            StorePointer.key == path,
        )
    )


def _under(
    column: InstrumentedAttribute[str], folder: str
) -> tuple[ColumnElement[str], ColumnElement[bool]]:
    """Return the rest of a path below `folder` and the test that it is below.

    Not `LIKE`, which ignores case on SQLite.
    """
    prefix = folder + "/" if folder else ""
    return (
        func.substr(column, len(prefix) + 1),
        func.substr(column, 1, len(prefix)) == prefix,
    )


def _file_rows_under(
    snapshot_id: uuid.UUID, folder: str, *columns: InstrumentedAttribute[Any]
) -> tuple[Select[Any], ColumnElement[str]]:
    rest, below = _under(StorePointer.key, folder)
    query = select(*columns).where(
        StorePointer.namespace == StoreNamespace.SNAPSHOT,
        StorePointer.snapshot_id == snapshot_id,
        below,
    )
    return query, rest


def _first_segment(rest: ColumnElement[str]) -> ColumnElement[str]:
    ended = rest.concat("/")
    return func.substr(ended, 1, str_position(ended, "/") - 1)


def _dir_entries(
    snapshot_id: uuid.UUID, folder: str
) -> tuple[Select[Any], Select[Any]]:
    """Select the DIR entry naming `folder`, and the child names of those beneath."""
    rest, below = _under(StoreSnapshotEntry.path, folder)
    dirs = (
        StoreSnapshotEntry.snapshot_id == snapshot_id,
        StoreSnapshotEntry.kind == SnapshotEntryKind.DIR,
    )
    return (
        select(StoreSnapshotEntry.id).where(*dirs, StoreSnapshotEntry.path == folder),
        select(_first_segment(rest)).where(*dirs, below).distinct(),
    )


def snapshot_children(
    db: Session, snapshot_id: uuid.UUID, folder: str
) -> tuple[Sequence[Row[Any]], set[str], bool]:
    """Return a folder's direct file rows, its folder names and its DIR evidence.

    The last says whether a DIR entry names the folder or lies beneath it.
    """
    query, rest = _file_rows_under(
        snapshot_id, folder, StorePointer.key, StorePointer.hash, StorePointer.size
    )
    direct = query.where(str_position(rest, "/") == 0).order_by(StorePointer.key)
    files = db.execute(direct).all()
    nested = query.where(str_position(rest, "/") > 0)
    dirs = set(db.scalars(nested.with_only_columns(_first_segment(rest)).distinct()))
    named, beneath = _dir_entries(snapshot_id, folder)
    children = set(db.scalars(beneath))
    has_dir_entry = bool(children) or db.scalar(named) is not None
    return files, dirs | children, has_dir_entry


def snapshot_zip_files(
    db: Session, snapshot_id: uuid.UUID, folder: str, limit: int
) -> Sequence[Row[Any]]:
    """Return up to `limit` files beneath a folder that a zip can carry."""
    query, rest = _file_rows_under(
        snapshot_id,
        folder,
        StorePointer.key,
        StorePointer.hash,
        StorePointer.size,
        StorePointer.mtime_ns,
        StorePointer.mode,
    )
    # Filtered before the limit, or hidden rows would shorten the zip unnoticed.
    query = query.where(
        str_position(rest, ".") != 1,
        str_position(rest, "/.") == 0,
        str_position(rest, "\\") == 0,
    )
    return db.execute(query.limit(limit)).all()


def snapshot_folder_exists(db: Session, snapshot_id: uuid.UUID, folder: str) -> bool:
    """Whether any file, hidden ones too, or DIR entry makes `folder` a folder."""
    query, _ = _file_rows_under(snapshot_id, folder, StorePointer.id)
    named, beneath = _dir_entries(snapshot_id, folder)
    return any(db.execute(q.limit(1)).first() for q in (query, named, beneath))


__all__ = [
    "commit_proposal",
    "current_commit",
    "read_snapshot",
    "run_snapshot",
    "snapshot_by_version",
    "snapshot_children",
    "snapshot_file",
    "snapshot_folder_exists",
    "snapshot_zip_files",
]
