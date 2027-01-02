"""The verdict rows: why a source file is not listed as converting.

A verdict is valid for one size and `written_ns` of the source file. A store link's
own `mtime_ns` changes when its blob is evicted and fetched again.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, TypeGuard

from sqlalchemy import delete, select, tuple_
from sqlalchemy.exc import IntegrityError

from pypsa_app.backend.database import db_now
from pypsa_app.backend.models import NetworkSourceVerdict, SourceOrigin, VerdictKind
from pypsa_app.backend.workdir import networks as workdir_networks
from pypsa_app.backend.workdir.record import read_stamp

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import datetime

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.workdir.networks import ScannedSource

# No scanned path starts with a dot, so a staged upload's row never meets a file's.
_STAGED_PREFIX = ".staged/"


def staged_key(filename: str) -> str:
    """Return the `path` a staged upload's verdict is stored under."""
    return f"{_STAGED_PREFIX}{workdir_networks.upload_listing_rel(filename)}"


def staged_listing_path(key: str) -> str | None:
    """Return the path a staged upload's row lists under, None for a file's row."""
    return key.removeprefix(_STAGED_PREFIX) if key.startswith(_STAGED_PREFIX) else None


def read_verdicts(db: Session, project: Project) -> dict[str, NetworkSourceVerdict]:
    """Return the project's verdicts keyed by source path."""
    rows = db.scalars(
        select(NetworkSourceVerdict).where(
            NetworkSourceVerdict.project_id == project.id
        )
    )
    verdicts = {row.path: row for row in rows}
    # Detached, so a later commit on the session does not expire them.
    for row in verdicts.values():
        db.expunge(row)
    return verdicts


def covers(
    verdict: NetworkSourceVerdict | None, source: ScannedSource
) -> TypeGuard[NetworkSourceVerdict]:
    """Whether the verdict was made for `source` as it is now."""
    return verdict is not None and (verdict.size, verdict.mtime_ns) == (
        source.size,
        source.written_ns,
    )


def known_origin(db: Session, project: Project, rel: str) -> SourceOrigin:
    """Return the origin of the source's record, or the one its verdict kept."""
    kept = db.scalar(
        select(NetworkSourceVerdict.origin).where(
            NetworkSourceVerdict.project_id == project.id,
            NetworkSourceVerdict.path == rel,
        )
    )
    if kept is SourceOrigin.UPLOAD:
        return SourceOrigin.UPLOAD
    existing = read_stamp(workdir_networks.record_dest(project, rel))
    if existing and existing.origin == "upload":
        return SourceOrigin.UPLOAD
    return SourceOrigin.CONVERTED


def db_clock(db: Session) -> datetime:
    """Return the database clock, the one a verdict's `retry_at` is compared against."""
    return db.execute(select(db_now())).scalar_one()


def set_verdict(
    db: Session,
    project: Project,
    path: str,
    verdict: NetworkSourceVerdict | None,
    *,
    only_if: Callable[[NetworkSourceVerdict | None], bool] | None = None,
) -> None:
    """Record, or with `None` clear, the verdict on source `path`.

    Skipped unless `only_if` holds under the lock.
    """
    stored = db.scalars(
        select(NetworkSourceVerdict)
        .where(
            NetworkSourceVerdict.project_id == project.id,
            NetworkSourceVerdict.path == path,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()
    if only_if is not None and not only_if(stored):
        db.rollback()
        return
    if stored is None and verdict is None:
        db.rollback()
        return
    if stored is not None:
        db.delete(stored)
        db.flush()
    if verdict is not None:
        verdict.project_id = project.id
        verdict.path = path
        db.add(verdict)
    try:
        db.commit()
    except IntegrityError:
        # Losing the concurrent-insert race is the refused compare-and-set.
        db.rollback()


def clear_asks(db: Session, project: Project, sources: Sequence[ScannedSource]) -> None:
    """Drop the unclaimed asks made for `sources` as they are now."""
    row = NetworkSourceVerdict
    db.execute(
        delete(row).where(
            row.project_id == project.id,
            row.kind == VerdictKind.FAILED,
            row.transient,
            row.attempts == 0,
            tuple_(row.path, row.size, row.mtime_ns).in_(
                [(s.path, s.size, s.written_ns) for s in sources]
            ),
        )
    )
    db.commit()


def prune_verdicts(db: Session, project: Project, keep: set[str]) -> None:
    """Drop every file's verdict whose path is not in `keep`."""
    stmt = delete(NetworkSourceVerdict).where(
        NetworkSourceVerdict.project_id == project.id,
        ~NetworkSourceVerdict.path.startswith(_STAGED_PREFIX, autoescape=True),
    )
    if keep:
        stmt = stmt.where(NetworkSourceVerdict.path.not_in(keep))
    db.execute(stmt)
    db.commit()
