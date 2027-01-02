"""Which run wrote a network file, read from the runs' jobs."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from posixpath import normpath
from typing import TYPE_CHECKING, overload

from sqlalchemy import Text, cast, or_, select

from pypsa_app.backend.models import Run, RunJob, RunJobStatus
from pypsa_app.backend.workdir.paths import project_dir

if TYPE_CHECKING:
    from collections.abc import Sequence
    from uuid import UUID

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.workdir.networks import ScannedSource

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


@overload
def epoch_ns(moment: datetime) -> int: ...
@overload
def epoch_ns(moment: None) -> None: ...
@overload
def epoch_ns(moment: datetime | None) -> int | None: ...
def epoch_ns(moment: datetime | None) -> int | None:
    """Return a naive UTC column value in the unit of a file's mtime."""
    if moment is None:
        return None
    return (moment.replace(tzinfo=UTC) - _EPOCH) // timedelta(microseconds=1) * 1000


def _moment(ns: int) -> datetime:
    """Return an mtime as a naive UTC column value, rounded down."""
    return (_EPOCH + timedelta(microseconds=ns // 1000)).replace(tzinfo=None)


def producing_runs(
    db: Session, project: Project, sources: Sequence[ScannedSource]
) -> dict[str, UUID]:
    """Return per source path the newest run that wrote the file as it is now.

    A file rewritten after the run, or left as the user had it by the run's delivery,
    has none.
    """
    unresolved = {source.path: source.written_ns for source in sources}
    if not unresolved:
        return {}
    oldest = _moment(min(unresolved.values()))
    newest = _moment(max(unresolved.values()))
    root = f"{project_dir(project).as_posix()}/"
    rows = db.execute(
        select(
            Run.id,
            Run.started_at,
            Run.completed_at,
            Run.files_not_applied,
            RunJob.outputs,
        )
        .join(RunJob, RunJob.run_id == Run.id)
        .where(
            Run.project_id == project.id,
            # A file no run wrote stays listed, so each scan would read every run.
            Run.started_at <= newest,
            or_(Run.completed_at.is_(None), Run.completed_at >= oldest),
            RunJob.status == RunJobStatus.COMPLETED,
            cast(RunJob.outputs, Text).ilike("%.nc%"),
        )
        .order_by(Run.created_at.desc(), Run.id)
        .execution_options(yield_per=500)
    )
    found: dict[str, UUID] = {}
    with rows:
        for run_id, started, completed, not_applied, outputs in rows:
            for output in outputs:
                path = normpath(output).removeprefix(root)
                written_ns = unresolved.get(path)
                if (
                    written_ns is not None
                    and path not in (not_applied or ())
                    and epoch_ns(started) <= written_ns
                    and (completed is None or written_ns <= epoch_ns(completed))
                ):
                    found[path] = run_id
                    del unresolved[path]
            if not unresolved:
                break
    return found
