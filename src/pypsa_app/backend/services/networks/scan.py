"""The network listing, a pure scan of the workdir, the verdict rows and the staging."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Literal
from uuid import UUID

from sqlalchemy.exc import IntegrityError

from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import VerdictKind
from pypsa_app.backend.schemas.network import NetworkEntry, ProjectNetworkListResponse
from pypsa_app.backend.services.networks.ahead import ahead_of
from pypsa_app.backend.services.networks.producers import epoch_ns, producing_runs
from pypsa_app.backend.services.networks.verdicts import (
    covers,
    db_clock,
    read_verdicts,
    staged_key,
    staged_listing_path,
)
from pypsa_app.backend.services.runs.live import first_live_start, live_run
from pypsa_app.backend.workdir import networks as workdir_networks
from pypsa_app.backend.workdir import uploads as workdir_uploads
from pypsa_app.backend.workdir.record import RECORD_FORMAT, network_name
from pypsa_app.backend.workflows.profile import (
    profile_for_project,
    result_pattern,
    run_folder,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import NetworkSourceVerdict, Project
    from pypsa_app.backend.workdir.networks import (
        NetworkScan,
        ScannedRecord,
        ScannedSource,
    )
    from pypsa_app.backend.workdir.record import ConversionStamp
    from pypsa_app.backend.workdir.uploads import StagedUpload

# A record younger than this is never swept, an upload publishes it before its source.
ORPHAN_GRACE_SECONDS = 60.0


@dataclass(frozen=True)
class NetworkListing:
    """The listing, and the work it found due for a reconcile."""

    entries: list[NetworkEntry] = field(default_factory=list)
    due_sources: list[ScannedSource] = field(default_factory=list)
    # Records whose source is gone, left out of `entries`.
    orphans: list[str] = field(default_factory=list)
    uploads: list[StagedUpload] = field(default_factory=list)
    stale: list[str] = field(default_factory=list)
    sources: set[str] = field(default_factory=set)
    # Records of a changed source that no conversion replaces, to remove.
    outdated: list[str] = field(default_factory=list)
    # The due sources somebody opened, which go first.
    asked: frozenset[str] = frozenset()
    # The sources whose record is up to date.
    current: list[ScannedSource] = field(default_factory=list)
    # A run is live, so only asked sources are due.
    live: bool = False

    @property
    def due(self) -> bool:
        """Whether any of the work lists holds something."""
        return bool(
            self.due_sources
            or self.orphans
            or self.uploads
            or self.stale
            or self.outdated
        )

    def work_keys(self) -> frozenset[str]:
        """One key per due item, so two listings can tell new work from seen work."""
        return frozenset(
            [s.path for s in self.due_sources]
            + self.orphans
            + [u.upload_id for u in self.uploads]
            + self.stale
            + self.outdated
        )


def display_name(stamp: ConversionStamp | None, path: str) -> str:
    return network_name(stamp.name if stamp else "") or PurePosixPath(path).stem


def ready_entry(record: ScannedRecord) -> NetworkEntry:
    stamp = record.stamp
    return NetworkEntry(
        path=record.path,
        state="ready",
        name=display_name(stamp, record.path),
        run_id=UUID(stamp.run_id) if stamp and stamp.run_id else None,
        source_path=stamp.source_path if stamp else None,
        version=record.version,
        origin=stamp.origin if stamp else "workflow",
    )


def _pending_entry(
    source: ScannedSource,
    state: Literal["available", "converting", "failed"],
    *,
    path: str | None = None,
    error: str | None = None,
) -> NetworkEntry:
    """List `source` under its record path, so its address survives the conversion."""
    return NetworkEntry(
        path=path or source.record,
        state=state,
        name=PurePosixPath(source.path).stem,
        error=error,
        source_path=source.path,
        origin="converted",
    )


def is_stale_record(source: ScannedSource, record: ScannedRecord | None) -> bool:
    """Whether the record is missing or was converted from another source.

    Where stamp and source both have a hash, it replaces the mtime.
    """
    if record is None:
        return True
    stamp = record.stamp
    if stamp is None:
        return False
    if stamp.format != RECORD_FORMAT or stamp.source_size != source.size:
        return True
    if stamp.source_sha256 and source.digest:
        return stamp.source_sha256 != source.digest
    return stamp.source_mtime_ns != source.mtime_ns


def _is_orphan(
    project: Project,
    record: ScannedRecord,
    sources: set[str],
    source_records: set[str],
) -> bool:
    """Whether the app converted `record` from a source that is gone."""
    stamp = record.stamp
    if stamp is None:
        return False
    if time.time() - int(record.version) / 1e9 < ORPHAN_GRACE_SECONDS:
        return False
    if stamp.source_path is None:
        return record.path not in source_records
    # A source of an unread format is not scanned, yet may still be there.
    return stamp.source_path not in sources and not workdir_networks.source_present(
        project, stamp.source_path
    )


def is_due(verdict: NetworkSourceVerdict | None, now: datetime) -> bool:
    """Whether work on a path with this verdict, or none, is due now.

    A `network` verdict is due so a claim can take its row over.
    """
    if verdict is None or verdict.kind is VerdictKind.NETWORK:
        return True
    return verdict.transient and (verdict.retry_at is None or verdict.retry_at <= now)


def _is_asked(
    verdict: NetworkSourceVerdict | None,
    source: ScannedSource,
    ahead: Callable[[ScannedSource], bool],
) -> bool:
    """Whether somebody opened the source and its conversion is still open.

    A claim counts the attempt, so only `ahead` tells a retry nobody asked for.
    """
    return (
        verdict is not None
        and verdict.kind is VerdictKind.FAILED
        and verdict.transient
        and covers(verdict, source)
        and (verdict.attempts == 0 or not ahead(source))
    )


def _scan_sources(
    found: NetworkScan,
    verdicts: dict[str, NetworkSourceVerdict],
    now: datetime,
    ahead: Callable[[ScannedSource], bool],
) -> tuple[
    list[NetworkEntry],
    list[ScannedSource],
    set[str],
    list[str],
    list[ScannedSource],
]:
    """Return the unconverted entries.

    Also the due sources, the records they supersede, the outdated ones and the
    sources whose record is up to date.
    """
    records = {record.path: record for record in found.records}
    pending: list[NetworkEntry] = []
    due_sources: list[ScannedSource] = []
    superseded: set[str] = set()
    outdated: list[str] = []
    claimed: set[str] = set()
    current: list[ScannedSource] = []
    for source in found.sources:
        record = records.get(source.record)
        conflict = source.record in claimed
        if not conflict and not is_stale_record(source, record):
            claimed.add(source.record)
            current.append(source)
            continue
        verdict = verdicts.get(source.path)
        if not covers(verdict, source):
            verdict = None
        kind = verdict.kind if verdict is not None else None
        # A record of another source, as a copied one, is not this source's to remove.
        own = (
            record is not None
            and record.stamp is not None
            and record.stamp.source_path == source.path
        )
        if kind is VerdictKind.NOT_NETWORK:
            if own and not conflict:
                superseded.add(source.record)
                outdated.append(source.record)
            continue
        if conflict:
            error = f"another network file already converts to {source.record}"
            pending.append(
                _pending_entry(source, "failed", path=source.path, error=error)
            )
            continue
        claimed.add(source.record)
        if record is not None:
            superseded.add(record.path)
        if kind is VerdictKind.NETWORK and not ahead(source):
            pending.append(_pending_entry(source, "available"))
            if own:
                outdated.append(source.record)
            continue
        if (
            verdict is not None
            and verdict.kind is VerdictKind.FAILED
            and not verdict.transient
        ):
            pending.append(_pending_entry(source, "failed", error=verdict.detail))
            continue
        # Without a verdict the head check is outstanding.
        pending.append(_pending_entry(source, "converting"))
        if is_due(verdict, now):
            due_sources.append(source)
    return pending, due_sources, superseded, outdated, current


def _with_runs(
    db: Session,
    project: Project,
    sources: list[ScannedSource],
    pending: list[NetworkEntry],
) -> list[NetworkEntry]:
    """Name the producing run, so a row keeps its group once it is ready."""
    unconverted = {entry.source_path for entry in pending}
    runs = producing_runs(db, project, [s for s in sources if s.path in unconverted])
    return [
        entry.model_copy(update={"run_id": runs.get(entry.source_path)})
        for entry in pending
    ]


def _scan_uploads(
    project: Project,
    verdicts: dict[str, NetworkSourceVerdict],
    now: datetime,
) -> tuple[list[NetworkEntry], list[StagedUpload], list[str]]:
    """Return the upload entries, the due uploads and the staging ids to drop."""
    # Ids first, so an upload finishing in between is held, never stale.
    staging_ids = workdir_uploads.list_staging_ids(project)
    staged = workdir_uploads.list_staged_uploads(project)
    held = {u.upload_id for u in staged}
    stale = [upload_id for upload_id in staging_ids if upload_id not in held]
    entries: list[NetworkEntry] = []
    due: list[StagedUpload] = []
    listing_paths: set[str] = set()
    for upload in staged:
        rel = workdir_networks.upload_listing_rel(upload.filename)
        listing_paths.add(rel)
        entries.append(
            NetworkEntry(
                path=rel,
                state="converting",
                name=PurePosixPath(upload.filename).stem,
                origin="upload",
            )
        )
        verdict = verdicts.get(staged_key(upload.filename))
        if verdict is not None and not verdict.transient:
            stale.append(upload.upload_id)
        elif is_due(verdict, now):
            due.append(upload)
    entries.extend(
        NetworkEntry(
            path=path,
            state="failed",
            name=PurePosixPath(path).stem,
            error=verdict.detail,
            origin="upload",
        )
        for key, verdict in verdicts.items()
        if (path := staged_listing_path(key)) is not None and path not in listing_paths
    )
    return entries, due, stale


def scan(db: Session, project: Project, *, live: bool) -> NetworkListing:
    """List the networks and the work due.

    While a run is `live` only asked sources it cannot be writing are due.
    """
    found = workdir_networks.scan_networks(project)
    verdicts = read_verdicts(db, project)
    now = db_clock(db)
    sources = {source.path for source in found.sources}
    source_records = {source.record for source in found.sources}
    orphans = [
        r.path for r in found.records if _is_orphan(project, r, sources, source_records)
    ]
    ahead = ahead_of(db, project, found.records, verdicts)
    pending, due_sources, superseded, outdated, current = _scan_sources(
        found, verdicts, now, ahead
    )
    pending = _with_runs(db, project, found.sources, pending)
    uploads, due_uploads, stale = _scan_uploads(project, verdicts, now)
    ready = [
        ready_entry(r)
        for r in found.records
        if r.path not in superseded and r.path not in orphans
    ]
    profile = profile_for_project(project)
    pattern = result_pattern(profile) if profile is not None else None
    entries = sorted(
        (
            entry.model_copy(
                update={"run_folder": run_folder(pattern, entry.source_path)}
            )
            for entry in (*ready, *pending, *uploads)
        ),
        key=lambda entry: entry.path,
    )
    asked = frozenset(
        s.path for s in due_sources if _is_asked(verdicts.get(s.path), s, ahead)
    )
    due_sources.sort(key=lambda s: s.path not in asked)
    if live:
        start = epoch_ns(first_live_start(db, project))
        return NetworkListing(
            entries=entries,
            due_sources=[
                s
                for s in due_sources
                if s.path in asked and (start is None or s.written_ns < start)
            ],
            sources=sources,
            current=current,
            asked=asked,
            live=True,
        )
    return NetworkListing(
        entries=entries,
        due_sources=due_sources,
        orphans=orphans,
        uploads=due_uploads,
        stale=stale,
        sources=sources,
        current=current,
        outdated=outdated,
        asked=asked,
    )


def enqueue_reconcile(db: Session, project_id: UUID) -> bool:
    """Open a `reconcile` job unless one is open, true when it did. Commits."""
    if queue.open_job(db, "reconcile", project_id) is not None:
        return False
    queue.enqueue(db, "reconcile", project_id, group_key=None)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return False
    return True


def list_networks(db: Session, project: Project) -> ProjectNetworkListResponse:
    """Return the project's networks, opening a reconcile job when work is due."""
    listing = scan(db, project, live=live_run(db, project) is not None)
    if listing.due:
        enqueue_reconcile(db, project.id)
    return ProjectNetworkListResponse(data=listing.entries)


def queue_record_conversion(db: Session, project: Project) -> None:
    """Scan the project and open a reconcile job when a conversion is due.

    Commits only when it opens one.
    """
    list_networks(db, project)


def openable_networks(db: Session, project: Project) -> list[NetworkEntry]:
    """Return the `ready` and `available` entries of `list_networks`."""
    return [
        entry
        for entry in list_networks(db, project).data
        if entry.state in ("ready", "available")
    ]
