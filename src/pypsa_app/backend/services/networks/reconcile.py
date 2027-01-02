"""The reconcile job body, every network file write the lifecycle makes."""

from __future__ import annotations

import contextlib
import logging
import sys
from datetime import timedelta
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from pypsa_app.backend.database import db_now, new_session
from pypsa_app.backend.errors import (
    DomainError,
    NotFoundError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.models import (
    NetworkSourceVerdict,
    Run,
    SourceOrigin,
    VerdictKind,
)
from pypsa_app.backend.services.networks.producers import epoch_ns
from pypsa_app.backend.services.networks.records import optional_network
from pypsa_app.backend.services.networks.scan import (
    NetworkListing,
    is_due,
    scan,
)
from pypsa_app.backend.services.networks.verdicts import (
    clear_asks,
    covers,
    db_clock,
    known_origin,
    prune_verdicts,
    read_verdicts,
    set_verdict,
    staged_key,
)
from pypsa_app.backend.services.projects.publish import (
    request_publish,
    sync_to_snapshot,
)
from pypsa_app.backend.services.runs.live import (
    RunInProgressError,
    live_run,
    require_workdir_writable,
)
from pypsa_app.backend.workdir import networks as workdir_networks
from pypsa_app.backend.workdir import tree as workdir_tree
from pypsa_app.backend.workdir import uploads as workdir_uploads
from pypsa_app.backend.workdir.conversion import convert_to_record
from pypsa_app.backend.workdir.record import (
    is_network_source,
    read_stamp,
)
from pypsa_app.backend.workflows.profile import profile_for_project

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence
    from datetime import datetime
    from pathlib import Path

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.workdir.networks import ScannedSource
    from pypsa_app.backend.workdir.uploads import StagedUpload

logger = logging.getLogger(__name__)

INTERRUPTED_DETAIL = "conversion did not complete"
_UNREADABLE_DETAIL = "the network file could not be read"
# Wait before the next attempt, indexed by the attempts made so far.
CONVERSION_RETRY_DELAYS = (60.0, 300.0)
MAX_CONVERSION_ATTEMPTS = 3


def _attempts_made(
    verdict: NetworkSourceVerdict | None, size: int, mtime_ns: int, *, by_stat: bool
) -> int:
    """Transient attempts already recorded for this stat of the source."""
    if verdict is None or not verdict.transient:
        return 0
    if by_stat and (verdict.size, verdict.mtime_ns) != (size, mtime_ns):
        return 0
    return verdict.attempts


def _claimable(
    verdict: NetworkSourceVerdict | None,
    size: int,
    mtime_ns: int,
    now: datetime,
    *,
    by_stat: bool,
) -> bool:
    """Whether the stored verdict leaves the work due."""
    if (
        by_stat
        and verdict is not None
        and (verdict.size, verdict.mtime_ns) != (size, mtime_ns)
    ):
        return True
    return is_due(verdict, now)


def _failed(
    *,
    size: int,
    mtime_ns: int,
    detail: str,
    origin: SourceOrigin,
    attempts: int = 1,
    transient: bool = False,
    retry_at: datetime | db_now | None = None,
) -> NetworkSourceVerdict:
    return NetworkSourceVerdict(
        size=size,
        mtime_ns=mtime_ns,
        kind=VerdictKind.FAILED,
        detail=f"{detail}; it will be retried" if transient else detail,
        transient=transient,
        attempts=attempts,
        retry_at=retry_at,
        origin=origin,
    )


def _claim(
    project: Project,
    rel: str,
    *,
    size: int,
    mtime_ns: int,
    origin: SourceOrigin,
    by_stat: bool,
    retry_delays: Sequence[float],
) -> NetworkSourceVerdict | None:
    """Write the verdict a crashed attempt would leave, or None when refused."""
    with new_session() as db:
        stored = read_verdicts(db, project).get(rel)
        made = _attempts_made(stored, size, mtime_ns, by_stat=by_stat)
        attempts = made + 1
        transient = attempts < MAX_CONVERSION_ATTEMPTS
        claim = _failed(
            size=size,
            mtime_ns=mtime_ns,
            detail=INTERRUPTED_DETAIL,
            origin=origin,
            attempts=attempts,
            transient=transient,
            retry_at=(
                db_now(timedelta(seconds=retry_delays[attempts - 1]))
                if transient
                else None
            ),
        )
        won = False

        now = db_clock(db)

        def only_if(current: NetworkSourceVerdict | None) -> bool:
            nonlocal won
            won = _attempts_made(
                current, size, mtime_ns, by_stat=by_stat
            ) == made and _claimable(current, size, mtime_ns, now, by_stat=by_stat)
            return won

        set_verdict(db, project, rel, claim, only_if=only_if)
        if not won:
            return None
        stored = read_verdicts(db, project).get(rel)
        return stored if stored is not None and stored.attempts == attempts else None


def _keep_failure(
    project: Project, rel: str, claim: NetworkSourceVerdict, detail: str
) -> None:
    """Rewrite the claimed row with the real detail, keeping its attempts and retry."""
    row = _failed(
        size=claim.size,
        mtime_ns=claim.mtime_ns,
        detail=detail,
        origin=claim.origin,
        attempts=claim.attempts,
        transient=claim.transient,
        retry_at=claim.retry_at,
    )
    with new_session() as db:
        set_verdict(
            db,
            project,
            rel,
            row,
            only_if=lambda stored: (
                stored is not None and stored.attempts == claim.attempts
            ),
        )


def _final_failure(
    project: Project, rel: str, claim: NetworkSourceVerdict, detail: str
) -> None:
    row = _failed(
        size=claim.size,
        mtime_ns=claim.mtime_ns,
        detail=detail,
        origin=claim.origin,
        attempts=claim.attempts,
    )
    with new_session() as db:
        set_verdict(db, project, rel, row)


def _clear(project: Project, rel: str) -> None:
    with new_session() as db:
        set_verdict(db, project, rel, None)


def _sniff(project: Project, source: ScannedSource) -> bool:
    """Whether `source` is a network file, recording what its head says."""
    target = workdir_tree.resolve_workdir_file(project, source.path)
    if is_network_source(target, source.path):
        with new_session() as db:
            row = NetworkSourceVerdict(
                size=source.size,
                mtime_ns=source.written_ns,
                kind=VerdictKind.NETWORK,
                origin=known_origin(db, project, source.path),
            )
            # An ask for this file stands.
            set_verdict(
                db,
                project,
                source.path,
                row,
                only_if=lambda stored: not covers(stored, source),
            )
        return True
    with new_session() as db:
        set_verdict(
            db,
            project,
            source.path,
            NetworkSourceVerdict(
                size=source.size,
                mtime_ns=source.written_ns,
                kind=VerdictKind.NOT_NETWORK,
                origin=known_origin(db, project, source.path),
            ),
        )
    return False


def _sniff_pass(project: Project, listing: NetworkListing, tried: set[str]) -> bool:
    """Check the head of every unchecked due source not `tried` yet.

    True when any was checked.
    """
    with new_session() as db:
        verdicts = read_verdicts(db, project)
    checked = False
    for source in listing.due_sources:
        if source.path in tried or covers(verdicts.get(source.path), source):
            continue
        tried.add(source.path)
        try:
            _sniff(project, source)
            checked = True
        except Exception:  # noqa: BLE001 one source never stops the rest
            _log_failure(project, "Network sniff failed", path=source.path)
    return checked


def _log_failure(project: Project, message: str, **extra: str) -> None:
    logger.warning(
        message,
        extra={"project_id": str(project.id), **extra},
        exc_info=sys.exc_info(),
    )


def _keeps_other_source(project: Project, rel: str) -> bool:
    """Whether the record `rel` converts to was made from another file, still there."""
    stamp = read_stamp(workdir_networks.record_dest(project, rel))
    other = stamp.source_path if stamp else None
    return (
        bool(other) and other != rel and workdir_networks.source_present(project, other)
    )


def _convert_source(
    project: Project,
    source: ScannedSource,
    claim: NetworkSourceVerdict,
    run: Run | None,
    producer: uuid.UUID | None,
    not_applied: frozenset[str],
) -> None:
    """Convert one claimed source into its record, or record why it failed."""
    rel = source.path
    path = workdir_tree.resolve_workdir_file(project, rel)
    started = epoch_ns(run.started_at) if run else None
    if rel in not_applied:
        run_id = None
    elif run and source.written_ns >= (started or 0):
        run_id = run.id
    else:
        run_id = producer
    profile = profile_for_project(project)
    currency = profile.currency if profile else None
    try:
        convert_to_record(
            path,
            workdir_networks.record_dest(project, rel),
            staging_root=workdir_networks.conversion_staging_root(project),
            origin=claim.origin.value,
            source_path=rel,
            run_id=run_id,
            display_name=PurePosixPath(rel).name,
            replace=True,
            currency=currency,
            source_sha256=source.digest,
        )
    except (UnprocessableError, UnavailableError, OSError) as exc:
        _log_failure(project, "Network conversion failed", source_path=rel)
        if not _keeps_other_source(project, rel):
            workdir_networks.discard_record(project, rel)
        if isinstance(exc, UnprocessableError):
            _final_failure(project, rel, claim, exc.detail)
        else:
            detail = exc.detail if isinstance(exc, DomainError) else _UNREADABLE_DETAIL
            _keep_failure(project, rel, claim, detail)
        return
    _clear(project, rel)


def _list(project: Project, run: Run | None) -> NetworkListing:
    """Scan, in live mode while a run other than the pass's own is live."""
    with new_session() as db:
        live = run is None and live_run(db, project) is not None
        return scan(db, project, live=live)


def _convert_one(
    project: Project,
    listing: NetworkListing,
    source: ScannedSource,
    run: Run | None,
    not_applied: frozenset[str],
    retry_delays: Sequence[float],
) -> None:
    try:
        with new_session() as db:
            verdict = read_verdicts(db, project).get(source.path)
            origin = known_origin(db, project, source.path)
        # Its head check failed, or it changed since: the next pass's work.
        if not covers(verdict, source):
            return
        # The reconcile job that claimed an ask may still be converting it.
        if run is not None and source.path in listing.asked and verdict.attempts > 0:
            return
        # An ask may name a file whose head was never checked.
        if verdict.attempts == 0 and not _sniff(project, source):
            return
        claim = _claim(
            project,
            source.path,
            size=source.size,
            mtime_ns=source.written_ns,
            origin=origin,
            by_stat=True,
            retry_delays=retry_delays,
        )
        if claim is None:
            return
        # A ready record naming this source may be a copy with another file's run.
        producer = next(
            (
                e.run_id
                for e in listing.entries
                if e.source_path == source.path and e.state != "ready"
            ),
            None,
        )
        _convert_source(project, source, claim, run, producer, not_applied)
    except Exception:  # noqa: BLE001 one source never stops the rest
        _log_failure(project, "Network reconcile failed", source_path=source.path)


def _convert_due(
    project: Project,
    listing: NetworkListing,
    run: Run | None,
    not_applied: frozenset[str],
    retry_delays: Sequence[float],
    tried: set[str],
    *,
    asked_only: bool = False,
) -> NetworkListing:
    """Convert what is due and not `tried` yet, returns the latest listing.

    It lists again after each conversion, so an ask made meanwhile goes next and a
    run starting meanwhile turns the rest of the pass live.
    """
    sniffed: set[str] = set()
    while True:
        # Again, since a file that proves no network frees its record path for another.
        while not asked_only and _sniff_pass(project, listing, sniffed):
            listing = _list(project, run)
        source = next(
            (
                s
                for s in listing.due_sources
                if s.path not in tried and (not asked_only or s.path in listing.asked)
            ),
            None,
        )
        if source is None:
            return listing
        tried.add(source.path)
        _convert_one(project, listing, source, run, not_applied, retry_delays)
        listing = _list(project, run)


def _convert_upload(project: Project, upload_id: str) -> str:
    """Convert the staged upload into the next free `networks/<stem>.record`."""
    staged = workdir_uploads.staged_upload_path(project, upload_id)
    filename = staged.name
    while True:
        # A run can start between staging and conversion.
        with new_session() as db:
            require_workdir_writable(db, project)
        rel = workdir_uploads.upload_record_rel(project, filename)
        source_rel = workdir_uploads.upload_source_rel(rel, filename)
        placed = workdir_uploads.place_upload_source(
            project, staged, source_rel, link=True
        )
        try:
            convert_to_record(
                placed,
                workdir_uploads.upload_record_dest(project, rel),
                staging_root=workdir_networks.conversion_staging_root(project),
                origin="upload",
                source_path=source_rel,
                run_id=None,
                display_name=filename,
                replace=False,
                currency=None,
            )
        except FileExistsError:
            placed.unlink(missing_ok=True)
            continue
        except BaseException:
            placed.unlink(missing_ok=True)
            raise
        try:
            workdir_uploads.publish_upload_source(project, placed, source_rel, rel)
        except FileExistsError:
            continue
        return rel


def _staged_stat(project: Project, upload_id: str) -> tuple[Path, int, int] | None:
    try:
        path = workdir_uploads.staged_upload_path(project, upload_id)
        stat = path.stat()
    except (NotFoundError, OSError):
        return None
    return path, stat.st_size, stat.st_mtime_ns


def _reconcile_upload(
    project: Project, upload: StagedUpload, retry_delays: Sequence[float]
) -> None:
    key = staged_key(upload.filename)
    staged = _staged_stat(project, upload.upload_id)
    if staged is None:
        return
    _path, size, mtime_ns = staged
    claim = _claim(
        project,
        key,
        size=size,
        mtime_ns=mtime_ns,
        origin=SourceOrigin.UPLOAD,
        by_stat=False,
        retry_delays=retry_delays,
    )
    if claim is None:
        return
    drop = False
    try:
        _convert_upload(project, upload.upload_id)
    except UnprocessableError as exc:
        _log_failure(project, "Upload conversion failed", upload_id=upload.upload_id)
        _final_failure(project, key, claim, exc.detail)
        drop = True
    except (UnavailableError, OSError, RunInProgressError) as exc:
        _log_failure(project, "Upload conversion failed", upload_id=upload.upload_id)
        detail = exc.detail if isinstance(exc, DomainError) else _UNREADABLE_DETAIL
        if claim.transient:
            _keep_failure(project, key, claim, detail)
        else:
            _final_failure(project, key, claim, detail)
            drop = True
    else:
        # The staging goes first, so a failed request cannot make the next pass
        # convert the upload again.
        _clear(project, key)
        drop = True
        with new_session() as db:
            request_publish(db, project.id, cause="upload")
            db.commit()
    finally:
        if drop:
            workdir_uploads.drop_staged_upload(project, upload.upload_id)


def _convert_uploads(
    project: Project,
    uploads: Sequence[StagedUpload],
    listing: NetworkListing,
    retry_delays: Sequence[float],
    tried: set[str],
) -> NetworkListing:
    """Convert the staged `uploads`, asked sources going before the next one."""
    for upload in uploads:
        if listing.live:
            break
        try:
            _reconcile_upload(project, upload, retry_delays)
        except Exception:  # noqa: BLE001 one source never stops the rest
            _log_failure(project, "Upload reconcile failed", upload_id=upload.upload_id)
        listing = _convert_due(
            project,
            _list(project, None),
            None,
            frozenset(),
            retry_delays,
            tried,
            asked_only=True,
        )
    return listing


def _discard_outdated(project: Project, record_rel: str) -> None:
    """Remove the record at `record_rel` if its source still differs from it."""
    if optional_network(project, record_rel) is None:
        with contextlib.suppress(NotFoundError):
            workdir_networks.delete_network_record(project, record_rel)


def _drop_met_asks(project: Project, listing: NetworkListing) -> None:
    """Drop asks made for a source while it was being converted.

    No conversion would claim them, and they would keep the project's jobs in front.
    """
    try:
        with new_session() as db:
            clear_asks(db, project, listing.current)
    except Exception:  # noqa: BLE001 a failed step never stops the next
        _log_failure(project, "Network ask cleanup failed")


def _sweep(project: Project, listing: NetworkListing) -> None:
    try:
        for rel in listing.orphans:
            workdir_networks.discard_orphan_record(project, rel)
        with new_session() as db:
            prune_verdicts(db, project, listing.sources)
    except Exception:  # noqa: BLE001 a failed step never stops the next
        _log_failure(project, "Network orphan sweep failed")
    try:
        for upload_id in listing.stale:
            workdir_uploads.drop_staged_upload(project, upload_id)
    except Exception:  # noqa: BLE001 a failed step never stops the next
        _log_failure(project, "Stale upload sweep failed")
    for rel in listing.outdated:
        try:
            _discard_outdated(project, rel)
        except Exception:  # noqa: BLE001 one record never stops the rest
            _log_failure(project, "Outdated record removal failed", record_path=rel)


def reconcile(
    project: Project,
    *,
    run: Run | None = None,
    not_applied: frozenset[str] = frozenset(),
    retry_delays: Sequence[float] = CONVERSION_RETRY_DELAYS,
) -> frozenset[str] | None:
    """Bring the networks in line with the workdir.

    While a run other than `run` is live, only asked sources it cannot be writing
    are converted. Returns the work keys (see `NetworkListing.work_keys`) the pass
    saw, or None when the scan failed. ``retry_delays`` is the wait before each
    further conversion attempt, indexed by the attempts made so far. A source in
    ``not_applied`` is the user's version, so its record does not name ``run``.
    """
    try:
        workdir_networks.exclude_records(project)
        listing = _list(project, run)
    except Exception:  # noqa: BLE001 a failed step never stops the next
        _log_failure(project, "Network scan failed")
        return None
    tried: set[str] = set()
    latest = _convert_due(project, listing, run, not_applied, retry_delays, tried)
    if run is None:
        # A run's finalize pass holds the workdir, an upload would burn an attempt.
        latest = _convert_uploads(project, listing.uploads, latest, retry_delays, tried)
    _drop_met_asks(project, latest)
    if not latest.live:
        _sweep(project, latest)
    # A live pass skips work of its first listing, which must not count as seen.
    return frozenset(tried) if latest.live else listing.work_keys() | tried


def settle_run_version(run_id: uuid.UUID, *, started_only: bool = False) -> bool:
    """Bring the hub's workdir to the version a delivered proposal wrote.

    The run's networks are converted too, so the hub's view and records show the
    run's files.

    Returns False when the sync is held, by another live run or a pending publish,
    and the workdir still lags the snapshot; the networks are then left unconverted.
    With `started_only` a queued run holds it only once its run job is claimed, as the
    open `delivery` job keeps an unclaimed one from starting.
    """
    with new_session() as db:
        run = db.get(Run, run_id)
        if run is None:
            return True
        project = run.project
        db.expunge_all()
    _, held = sync_to_snapshot(project.id, own_run=run_id, started_only=started_only)
    if held:
        return False
    reconcile(project, run=run)
    return True
