"""The reconcile job body, every network file write the lifecycle makes."""

from __future__ import annotations

import contextlib
import logging
import socket
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, Self

import httpx

from pypsa_app.backend.database import db_now, new_session
from pypsa_app.backend.errors import (
    DomainError,
    NotFoundError,
    PayloadTooLargeError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.models import (
    NetworkSourceVerdict,
    Run,
    SourceOrigin,
    VerdictKind,
)
from pypsa_app.backend.services.networks.scan import (
    NetworkListing,
    is_due,
    scan,
    upload_failure,
)
from pypsa_app.backend.services.networks.verdicts import (
    db_clock,
    prune_verdicts,
    read_verdicts,
    set_verdict,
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
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.uploads import (
    max_upload_bytes,
    stream_to_file_with_limit,
)
from pypsa_app.backend.utils.validation import validate_external_url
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
    from collections.abc import Iterable, Iterator, Sequence
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.workdir.networks import ScannedSource
    from pypsa_app.backend.workdir.uploads import StagedUpload

logger = logging.getLogger(__name__)

INTERRUPTED_DETAIL = "conversion did not complete"
_UNREADABLE_DETAIL = "the network file could not be read"
_DOWNLOAD_DETAIL = "The remote file could not be downloaded"
# Wait before the next attempt, indexed by the attempts made so far.
CONVERSION_RETRY_DELAYS = (60.0, 300.0)
MAX_CONVERSION_ATTEMPTS = 3
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _started_ns(run: Run | None) -> int | None:
    if run is None or run.started_at is None:
        return None
    started = run.started_at.replace(tzinfo=UTC)
    return (started - _EPOCH) // timedelta(microseconds=1) * 1000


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
    if not by_stat:
        verdict = upload_failure(verdict)
    elif verdict is not None and (verdict.size, verdict.mtime_ns) != (size, mtime_ns):
        return True
    return is_due(verdict, now)


def _known_origin(db: Session, project: Project, rel: str) -> SourceOrigin:
    """Return the origin of the source's record, or the one its failure verdict kept."""
    verdict = read_verdicts(db, project).get(rel)
    if verdict is not None and verdict.origin is SourceOrigin.UPLOAD:
        return SourceOrigin.UPLOAD
    existing = read_stamp(workdir_networks.record_dest(project, rel))
    if existing and existing.origin == "upload":
        return SourceOrigin.UPLOAD
    return SourceOrigin.CONVERTED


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
    """Whether `source` is a network file, recording a verdict when it is none."""
    target = workdir_tree.resolve_workdir_file(project, source.path)
    if is_network_source(target, source.path):
        return True
    with new_session() as db:
        set_verdict(
            db,
            project,
            source.path,
            NetworkSourceVerdict(
                size=source.size,
                mtime_ns=source.mtime_ns,
                kind=VerdictKind.NOT_NETWORK,
            ),
        )
    return False


def _covered(verdict: NetworkSourceVerdict | None, source: ScannedSource) -> bool:
    return verdict is not None and (verdict.size, verdict.mtime_ns) == (
        source.size,
        source.mtime_ns,
    )


def _sniff_pass(project: Project, listing: NetworkListing) -> tuple[set[str], bool]:
    """Sniff the due unverdicted sources, return networks and a none flag."""
    with new_session() as db:
        verdicts = read_verdicts(db, project)
    networks: set[str] = set()
    changed = False
    for source in listing.due_sources:
        if _covered(verdicts.get(source.path), source):
            continue
        try:
            if _sniff(project, source):
                networks.add(source.path)
            else:
                changed = True
        except Exception:  # noqa: BLE001 one source never stops the rest
            _log_failure(project, "Network sniff failed", path=source.path)
    return networks, changed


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
    not_applied: frozenset[str],
) -> None:
    """Convert one claimed source into its record, or record why it failed."""
    rel = source.path
    path = workdir_tree.resolve_workdir_file(project, rel)
    started = _started_ns(run)
    written = source.mtime_ns >= (started or 0) and rel not in not_applied
    run_id = run.id if run and written else None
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


def _convert_due(
    project: Project,
    listing: NetworkListing,
    run: Run | None,
    not_applied: frozenset[str],
    retry_delays: Sequence[float],
) -> None:
    networks, changed = _sniff_pass(project, listing)
    if changed:
        with new_session() as db:
            listing = scan(db, project, live=False)
    for source in listing.due_sources:
        try:
            with new_session() as db:
                verdict = read_verdicts(db, project).get(source.path)
                origin = _known_origin(db, project, source.path)
            if not _covered(verdict, source) and source.path not in networks:
                if not _sniff(project, source):
                    continue
            elif verdict is not None and verdict.kind is VerdictKind.NOT_NETWORK:
                continue
            claim = _claim(
                project,
                source.path,
                size=source.size,
                mtime_ns=source.mtime_ns,
                origin=origin,
                by_stat=True,
                retry_delays=retry_delays,
            )
            if claim is None:
                continue
            _convert_source(project, source, claim, run, not_applied)
        except Exception:  # noqa: BLE001 one source never stops the rest
            _log_failure(project, "Network reconcile failed", source_path=source.path)


def _within_deadline(
    chunks: Iterable[bytes], deadline: float, limit: int
) -> Iterator[bytes]:
    """Yield `chunks`, refusing the next one once `deadline` has passed."""
    for chunk in chunks:
        if time.monotonic() > deadline:
            msg = f"the download did not finish within {limit} s"
            raise UnprocessableError(msg)
        yield chunk


class _Watchdog:
    """Shuts down every socket a download opened once its deadline passes.

    A shutdown wakes any blocked read, nested TLS and slow header drips included.
    """

    def __init__(self, deadline: float) -> None:
        self._deadline = deadline
        self._sockets: list[socket.socket] = []
        self._lock = threading.Lock()
        self._done = threading.Event()
        self.fired = False
        self._thread = threading.Thread(target=self._watch, daemon=True)

    def _watch(self) -> None:
        # ponytail: polls every 0.5 s, so the cut lands up to 0.5 s past the deadline
        while not self._done.wait(0.5):
            if time.monotonic() >= self._deadline:
                self._fire()
                return

    def trace(self, event: str, info: dict[str, Any]) -> None:
        """Collect each new socket as the httpx `trace` extension hook.

        TLS wraps detach the plain socket, so the wrapped one is collected too.
        """
        if not event.endswith(("connect_tcp.complete", "start_tls.complete")):
            return
        sock = info["return_value"].get_extra_info("socket")
        with self._lock:
            self._sockets.append(sock)
            if self.fired:
                self._shutdown(sock)

    def _fire(self) -> None:
        with self._lock:
            self.fired = True
            for sock in self._sockets:
                self._shutdown(sock)

    @staticmethod
    def _shutdown(sock: socket.socket) -> None:
        with contextlib.suppress(OSError):
            sock.shutdown(socket.SHUT_RDWR)

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._done.set()


def _download(project: Project, upload_id: str, url: str) -> None:
    """Download `url` into the staged upload, refusing redirects and oversize bodies."""
    try:
        validate_external_url(url)
    except ValueError as exc:
        raise UnprocessableError(str(exc)) from exc
    max_bytes = max_upload_bytes()
    path = workdir_uploads.staged_upload_path(project, upload_id)
    partial = workdir_uploads.partial_upload_path(path)
    timeout = httpx.Timeout(connect=10, read=30, write=None, pool=5)
    limit = settings.networks.import_timeout
    deadline = time.monotonic() + limit
    with _Watchdog(deadline) as watchdog:
        try:
            _fetch(url, partial, timeout, watchdog, deadline, limit, max_bytes)
        except httpx.TransportError as exc:
            if not watchdog.fired and time.monotonic() <= deadline:
                raise
            msg = f"the download did not finish within {limit} s"
            raise UnprocessableError(msg) from exc
    workdir_uploads.finish_staged_upload(path)


def _fetch(
    url: str,
    partial: Path,
    timeout: httpx.Timeout,
    watchdog: _Watchdog,
    deadline: float,
    limit: int,
    max_bytes: int,
) -> None:
    with (
        httpx.Client(timeout=timeout, follow_redirects=False) as client,
        client.stream("GET", url, extensions={"trace": watchdog.trace}) as resp,
    ):
        if resp.is_redirect:
            msg = "URL returned a redirect. Provide a direct download link."
            raise UnprocessableError(msg)
        if resp.is_error:
            msg = f"The remote server answered {resp.status_code}"
            raise UnprocessableError(msg)
        content_length = resp.headers.get("content-length")
        if content_length and int(content_length) > max_bytes:
            max_mb = settings.networks.max_upload_size_mb
            msg = f"Remote file too large. Maximum: {max_mb} MB"
            raise UnprocessableError(msg)
        chunks = _within_deadline(resp.iter_bytes(), deadline, limit)
        try:
            stream_to_file_with_limit(chunks, partial, max_bytes)
        except BaseException:
            partial.unlink(missing_ok=True)
            raise
        # A cut socket ends a body framed by connection close as if complete.
        if watchdog.fired:
            partial.unlink(missing_ok=True)
            msg = f"the download did not finish within {limit} s"
            raise UnprocessableError(msg)


def _convert_upload(project: Project, upload_id: str) -> str:
    """Convert the staged upload into the next free `networks/<stem>.record`."""
    staged = workdir_uploads.staged_upload_path(project, upload_id)
    filename = staged.name
    while True:
        # The staging-time check can be stale after a slow download.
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


def _download_failed(
    project: Project, upload_id: str, url: str, rel: str, claim: NetworkSourceVerdict
) -> bool:
    """Fetch the upload URL; on failure record it as final and return True."""
    try:
        _download(project, upload_id, url)
    except (UnprocessableError, PayloadTooLargeError) as exc:
        _log_failure(project, "Upload download refused", upload_path=rel)
        _final_failure(project, rel, claim, exc.detail)
        return True
    except (httpx.HTTPError, OSError):
        _log_failure(project, "Upload download failed", upload_path=rel)
        _final_failure(project, rel, claim, _DOWNLOAD_DETAIL)
        return True
    return False


def _reconcile_upload(
    project: Project, upload: StagedUpload, retry_delays: Sequence[float]
) -> None:
    rel = workdir_networks.upload_listing_rel(upload.filename)
    if workdir_uploads.is_receiving_upload(project, upload.upload_id):
        return
    staged = _staged_stat(project, upload.upload_id)
    if staged is None:
        return
    _path, size, mtime_ns = staged
    claim = _claim(
        project,
        rel,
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
        if (
            upload.url is not None
            and size == 0
            and _download_failed(project, upload.upload_id, upload.url, rel, claim)
        ):
            drop = True
            return
        _convert_upload(project, upload.upload_id)
    except UnprocessableError as exc:
        _log_failure(project, "Upload conversion failed", upload_path=rel)
        _final_failure(project, rel, claim, exc.detail)
        drop = True
    except (UnavailableError, OSError, RunInProgressError) as exc:
        _log_failure(project, "Upload conversion failed", upload_path=rel)
        detail = exc.detail if isinstance(exc, DomainError) else _UNREADABLE_DETAIL
        if claim.transient:
            _keep_failure(project, rel, claim, detail)
        else:
            _final_failure(project, rel, claim, detail)
            drop = True
    else:
        # The staging goes first, so a failed request cannot make the next pass
        # convert the upload again.
        _clear(project, rel)
        drop = True
        with new_session() as db:
            request_publish(db, project.id, cause="upload")
            db.commit()
    finally:
        if drop:
            workdir_uploads.drop_staged_upload(project, upload.upload_id)


def _convert_uploads(
    project: Project, listing: NetworkListing, retry_delays: Sequence[float]
) -> None:
    for upload in listing.uploads:
        try:
            _reconcile_upload(project, upload, retry_delays)
        except Exception:  # noqa: BLE001 one source never stops the rest
            _log_failure(project, "Upload reconcile failed", upload_id=upload.upload_id)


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


def reconcile(
    project: Project,
    *,
    run: Run | None = None,
    not_applied: frozenset[str] = frozenset(),
    retry_delays: Sequence[float] = CONVERSION_RETRY_DELAYS,
) -> frozenset[str] | None:
    """Bring the networks in line with the workdir, a no-op while a run is live.

    Returns the work keys (see `NetworkListing.work_keys`) the pass saw, or None when
    it did nothing. ``retry_delays`` is the wait before each further conversion
    attempt, indexed by the attempts made so far. A source in ``not_applied`` is the
    user's version, so its record does not name ``run``.
    """
    if run is None:
        with new_session() as db:
            if live_run(db, project) is not None:
                return None
    try:
        workdir_networks.exclude_records(project)
        with new_session() as db:
            listing = scan(db, project, live=False)
    except Exception:  # noqa: BLE001 a failed step never stops the next
        _log_failure(project, "Network scan failed")
        return None
    _convert_due(project, listing, run, not_applied, retry_delays)
    if run is None:
        # A run's finalize pass holds the workdir, an upload would burn an attempt.
        _convert_uploads(project, listing, retry_delays)
    _sweep(project, listing)
    return listing.work_keys()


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
