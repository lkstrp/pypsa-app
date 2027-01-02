"""One network record: its detail, its path lookup, opening and deletion."""

from __future__ import annotations

import contextlib
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from pypsa_app.backend.database import begin_write, new_session
from pypsa_app.backend.errors import (
    ConflictError,
    NetworkConvertingError,
    NotFoundError,
    UnprocessableError,
)
from pypsa_app.backend.models import (
    NetworkSourceVerdict,
    ProjectRole,
    VerdictKind,
)
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.schemas.network import NetworkDetail
from pypsa_app.backend.services.access.policy import require, resolved_role
from pypsa_app.backend.services.networks.info import record_info
from pypsa_app.backend.services.networks.scan import (
    display_name,
    enqueue_reconcile,
    is_stale_record,
    ready_entry,
    scan,
)
from pypsa_app.backend.services.networks.verdicts import (
    covers,
    known_origin,
    read_verdicts,
    set_verdict,
    staged_key,
    staged_listing_path,
)
from pypsa_app.backend.services.projects.publish import request_publish
from pypsa_app.backend.services.runs.live import live_run
from pypsa_app.backend.workdir import networks as workdir_networks
from pypsa_app.backend.workdir import uploads as workdir_uploads
from pypsa_app.backend.workdir.networks import ScannedRecord, ScannedSource
from pypsa_app.backend.workdir.record import (
    SUPPORTED_SOURCE_SUFFIXES,
    read_stamp,
    record_version,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.network import NetworkEntry
    from pypsa_app.backend.services.access.policy import Access


def require_network(project: Project, path: str) -> Path:
    """Return the record directory at `path`, or `NotFoundError`.

    A record that differs from the source beside it is not found either.
    """
    record_dir = workdir_networks.network_record_dir(project, path)
    stamp = read_stamp(record_dir)
    if stamp is None:
        return record_dir
    source = workdir_networks.source_beside(project, path, stamp)
    record = ScannedRecord(path, stamp, record_version(record_dir))
    if (
        source is not None
        and is_stale_record(source, record)
        and (source.path == stamp.source_path or not _is_no_network(project, source))
    ):
        msg = "Network not found"
        raise NotFoundError(msg)
    return record_dir


def _is_no_network(project: Project, source: ScannedSource) -> bool:
    """Whether the head check found `source` to be no network file."""
    with new_session() as db:
        verdict = read_verdicts(db, project).get(source.path)
    return (
        verdict is not None
        and verdict.kind is VerdictKind.NOT_NETWORK
        and covers(verdict, source)
    )


def optional_network(project: Project, path: str) -> Path | None:
    """`require_network`, with `None` where it finds nothing."""
    try:
        return require_network(project, path)
    except NotFoundError:
        return None


def _store_ask(project: Project, source: ScannedSource) -> None:
    """Ask for `source` to be converted, unless it is asked for already."""

    def unasked(stored: NetworkSourceVerdict | None) -> bool:
        return (
            stored is None
            or stored.kind is VerdictKind.NETWORK
            or not covers(stored, source)
        )

    with new_session() as db:
        # Two opens at once must queue up on SQLite, not fail on the lock upgrade.
        begin_write(db)
        ask = NetworkSourceVerdict(
            size=source.size,
            mtime_ns=source.written_ns,
            kind=VerdictKind.FAILED,
            transient=True,
            attempts=0,
            origin=known_origin(db, project, source.path),
        )
        set_verdict(db, project, source.path, ask, only_if=unasked)


def request_conversions(project: Project, sources: Sequence[ScannedSource]) -> None:
    """Ask for `sources` to be converted, on sessions of its own.

    A job opens only for one that is due, as an open page asks again until it is.
    """
    for source in sources:
        _store_ask(project, source)
    asked = {source.path for source in sources}
    with new_session() as db:
        live = live_run(db, project) is not None
        due = {source.path for source in scan(db, project, live=live).due_sources}
        db.rollback()
        if asked & due:
            begin_write(db)
            enqueue_reconcile(db, project.id)


def _listed(db: Session, project: Project) -> dict[str, NetworkEntry]:
    return {entry.path: entry for entry in scan(db, project, live=False).entries}


def _ask(project: Project, entries: Sequence[NetworkEntry]) -> None:
    sources = [
        source
        for entry in entries
        # An upload has no source yet and is converted ahead anyway.
        if entry.source_path is not None
        and (source := workdir_networks.source_at(project, entry.source_path))
    ]
    if sources:
        request_conversions(project, sources)


def open_networks(db: Session, project: Project, paths: Sequence[str]) -> list[Path]:
    """Return the record directories at `paths`, asking for those not converted yet.

    Raises `NetworkConvertingError` once asked, `UnprocessableError` for a failed
    conversion and `NotFoundError` for a path that lists no network.
    """
    found = [optional_network(project, path) for path in paths]
    records = [record for record in found if record is not None]
    if len(records) == len(paths):
        return records
    listed = _listed(db, project)
    waiting: list[NetworkEntry] = []
    for path, record in zip(paths, found, strict=True):
        if record is not None:
            continue
        entry = listed.get(PurePosixPath(path).as_posix())
        if entry is None:
            msg = f"Network {path} not found"
            raise NotFoundError(msg)
        if entry.state == "failed":
            msg = f"Network {path} could not be converted: {entry.error}"
            raise UnprocessableError(msg)
        if entry.state != "ready":
            waiting.append(entry)
    if waiting:
        _ask(project, waiting)
        raise NetworkConvertingError(waiting[0].path)
    # Converted since the first look.
    return [require_network(project, path) for path in paths]


def open_network(db: Session, project: Project, path: str) -> Path:
    """`open_networks` of one path."""
    [record_dir] = open_networks(db, project, [path])
    return record_dir


def network_name(record_dir: Path, path: str) -> str:
    """Return the display name of the record at `path`, the one the listing shows."""
    return display_name(read_stamp(record_dir), path)


def script_source(project: Project, source_path: str | None) -> str | None:
    """Return `source_path` if `pypsa.Network` can open it, else `None`.

    The suffix is matched case-sensitively, as PyPSA matches it.
    """
    if (
        source_path is None
        or PurePosixPath(source_path).suffix not in SUPPORTED_SOURCE_SUFFIXES
        or not workdir_networks.source_present(project, source_path)
    ):
        return None
    return source_path


def record_source(project: Project, record_dir: Path) -> str | None:
    """Return the `script_source` of the record at `record_dir`."""
    stamp = read_stamp(record_dir)
    return script_source(project, stamp.source_path if stamp else None)


def network_detail(db: Session, access: Access, path: str) -> NetworkDetail:
    """Return the network at `path` with the headline facts its record carries.

    One that is not converted is asked for and returns its listing entry alone.
    """
    project = access.project
    record_dir = optional_network(project, path)
    listed = _listed(db, project).get(PurePosixPath(path).as_posix())
    if record_dir is None:
        if listed is None:
            msg = "Network not found"
            raise NotFoundError(msg)
        if listed.state != "ready":
            if listed.state != "failed":
                _ask(project, [listed])
                listed = listed.model_copy(update={"state": "converting"})
            return NetworkDetail(
                **listed.model_dump(), effective_role=resolved_role(access)
            )
        record_dir = require_network(project, path)
    stamp = read_stamp(record_dir)
    entry = ready_entry(ScannedRecord(path, stamp, record_version(record_dir)))
    if listed is not None:
        update: dict[str, object] = {"run_folder": listed.run_folder}
        if listed.state != "ready":
            update |= {"state": listed.state, "error": listed.error}
        entry = entry.model_copy(update=update)
    info = record_info(record_dir)
    meta = info["meta"]
    tags = meta.get("tags") if meta else None
    return NetworkDetail(
        **entry.model_dump(),
        dimensions=info["dimensions"],
        components_count=info["components_count"],
        meta=meta,
        facets=info["facets"],
        tags=tags if isinstance(tags, list) else None,
        effective_role=resolved_role(access),
    )


def _clear_upload_failure(db: Session, project: Project, path: str) -> bool:
    """Clear the failed-upload verdict listed at `path`, leaving any file in place."""
    key = staged_key(PurePosixPath(path).name)
    if staged_listing_path(key) != path or key not in read_verdicts(db, project):
        return False
    set_verdict(db, project, key, None)
    return True


def delete_network(access: Access, path: str) -> MessageResponse:
    """Remove the uploaded network at `path`, or a failed upload's verdict."""
    require(access, ProjectRole.EDITOR)
    project = access.project
    # Not `require_network`: a record whose source changed can still be deleted.
    try:
        record_dir = workdir_networks.network_record_dir(project, path)
    except NotFoundError:
        with new_session() as db:
            cleared = _clear_upload_failure(db, project, path)
        if cleared:
            name = PurePosixPath(path).stem
            return MessageResponse(message=f"Network {name} deleted successfully")
        record_dir = workdir_networks.network_record_dir(project, path)
    stamp = read_stamp(record_dir)
    if stamp is None or stamp.origin != "upload":
        msg = (
            "Only an uploaded network can be deleted; this one is regenerated "
            "from its source file or by a workflow"
        )
        raise ConflictError(msg)
    # Source first, or a record deleted ahead of it would resurrect as a converted one.
    if stamp.source_path and workdir_networks.converts_to(stamp.source_path, path):
        workdir_uploads.remove_source(project, stamp.source_path)
    # A sweep may have deleted it already.
    with contextlib.suppress(NotFoundError):
        workdir_networks.delete_network_record(project, path)
    with new_session() as db:
        request_publish(db, project.id, cause="write")
        db.commit()
    name = PurePosixPath(path).stem
    return MessageResponse(message=f"Network {name} deleted successfully")
