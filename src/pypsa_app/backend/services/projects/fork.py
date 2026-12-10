"""Copy a project for a session fork: database rows, then the working directory."""

from __future__ import annotations

import logging
import re
import shutil
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from pypsa_app.backend.models import (
    BoardEntry,
    MapDocument,
    NetworkSourceVerdict,
    Report,
)
from pypsa_app.backend.services.projects.project import add_fork_project
from pypsa_app.backend.workdir.paths import (
    project_dir,
    session_dir,
    session_relpath,
    sessions_dir,
    write_project_identity,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, User


logger = logging.getLogger(__name__)


# Characters that glue an id into a larger filename or path segment.
_NAME_CHAR = r"[\w./\\-]"


class IdMap:
    """Old to new UUID strings, applied to ids embedded in copied JSON and text.

    An id is replaced where it stands as its own token: a whole string, an
    attribute value, a quoted JSON field. Inside a filename or path it is kept,
    since ``copy_project_files`` copies those files under their own names. The
    dirs the copy does rename are registered with ``add_dir`` and
    ``add_session``, and their path prefixes are rewritten.
    """

    def __init__(self) -> None:
        self._map: dict[str, str] = {}
        self._dirs: dict[str, str] = {}
        self._pattern: re.Pattern[str] | None = None

    def add(self, old: uuid.UUID | str, new: uuid.UUID | str) -> None:
        self._map[str(old)] = str(new)
        self._pattern = None

    def add_dir(self, old: Path | str, new: Path | str) -> None:
        """Rewrite paths under ``old`` to sit under ``new``."""
        self._dirs[str(old).rstrip("/\\")] = str(new).rstrip("/\\")
        self._pattern = None

    def add_session(self, old: uuid.UUID | str, new: uuid.UUID | str) -> None:
        """Map a session id, and its dir as ``copy_project_files`` renames it."""
        self.add(old, new)
        self.add_dir(session_relpath(old), session_relpath(new))

    def get(self, old: uuid.UUID | str) -> str | None:
        return self._map.get(str(old))

    def remap(self, value: Any) -> Any:
        """``value`` with every known id and renamed dir inside its strings
        replaced.

        Walks dict values, lists and strings.
        """
        if not self._map and not self._dirs:
            return value
        if self._pattern is None:
            self._pattern = self._compile()
        return self._walk(value, self._pattern)

    def _compile(self) -> re.Pattern[str]:
        alternatives = []
        if self._dirs:
            # Longest first, so a deeper dir wins where two start at one spot.
            dirs = sorted(self._dirs, key=len, reverse=True)
            alternatives.append(
                rf"(?P<dir>{'|'.join(map(re.escape, dirs))})(?![\w-]|\.\w)"
            )
        if self._map:
            ids = "|".join(map(re.escape, self._map))
            alternatives.append(rf"(?<!{_NAME_CHAR})(?P<id>{ids})(?![\w/\\-]|\.\w)")
        return re.compile("|".join(alternatives))

    def _replace(self, match: re.Match[str]) -> str:
        table = self._dirs if match.lastgroup == "dir" else self._map
        return table[match.group(0)]

    def _walk(self, value: Any, pattern: re.Pattern[str]) -> Any:
        if isinstance(value, str):
            return pattern.sub(self._replace, value)
        if isinstance(value, dict):
            return {k: self._walk(v, pattern) for k, v in value.items()}
        if isinstance(value, list):
            return [self._walk(v, pattern) for v in value]
        return value


def copy_project(
    db: Session,
    source: Project,
    owner: User,
    *,
    id_map: IdMap | None = None,
) -> tuple[Project, IdMap]:
    """Copy ``source``'s rows into a new provisioned project owned by ``owner``.

    Flushes without committing. Board entries come across without their message
    link; the caller sets it once the copied messages exist.
    """
    id_map = id_map if id_map is not None else IdMap()
    project = add_fork_project(db, source, owner)
    id_map.add(source.id, project.id)
    id_map.add_dir(project_dir(source), project_dir(project))

    reports = db.scalars(select(Report).where(Report.project_id == source.id)).all()
    maps = db.scalars(
        select(MapDocument).where(MapDocument.project_id == source.id)
    ).all()
    entries = db.scalars(
        select(BoardEntry).where(BoardEntry.project_id == source.id)
    ).all()
    for row_id in (
        *(r.id for r in reports),
        *(m.id for m in maps),
        *(e.id for e in entries),
    ):
        id_map.add(row_id, uuid.uuid4())

    for report in reports:
        db.add(
            Report(
                id=_as_uuid(id_map.get(report.id)),
                project_id=project.id,
                name=report.name,
                slug=report.slug,
                markdown=id_map.remap(report.markdown),
                created_at=report.created_at,
                updated_at=report.updated_at,
            )
        )
    for doc in maps:
        db.add(
            MapDocument(
                id=_as_uuid(id_map.get(doc.id)),
                project_id=project.id,
                name=doc.name,
                spec=id_map.remap(doc.spec),
                created_at=doc.created_at,
                updated_at=doc.updated_at,
            )
        )
    for entry in entries:
        db.add(
            BoardEntry(
                id=_as_uuid(id_map.get(entry.id)),
                project_id=project.id,
                scope_kind=entry.scope_kind,
                scope_id=id_map.remap(entry.scope_id),
                position=entry.position,
                slug=entry.slug,
                definition=id_map.remap(entry.definition),
                fingerprint=entry.fingerprint,
                caption=entry.caption,
                title=entry.title,
                origin=entry.origin,
                created_at=entry.created_at,
            )
        )

    verdicts = db.scalars(
        select(NetworkSourceVerdict).where(NetworkSourceVerdict.project_id == source.id)
    ).all()
    db.add_all(
        NetworkSourceVerdict(
            project_id=project.id,
            path=v.path,
            size=v.size,
            mtime_ns=v.mtime_ns,
            kind=v.kind,
            origin=v.origin,
            detail=v.detail,
            transient=v.transient,
            attempts=v.attempts,
            retry_at=v.retry_at,
        )
        for v in verdicts
    )
    db.flush()
    return project, id_map


def _as_uuid(value: str | None) -> uuid.UUID | None:
    return uuid.UUID(value) if value else None


def copy_project_files(
    source: Project, dest: Project, *, session_ids: dict[uuid.UUID, uuid.UUID]
) -> None:
    """Copy ``source``'s working directory into ``dest``'s and stamp its identity.

    Of the app-owned session dirs only those in ``session_ids`` come across, renamed
    to the new session id. A failed copy removes the partial destination.
    """
    src, dst = project_dir(source), project_dir(dest)
    source_sessions = sessions_dir(source)
    kept_names = {str(old) for old in session_ids}

    def ignore(directory: str, names: list[str]) -> list[str]:
        if Path(directory) == source_sessions:
            return [n for n in names if n not in kept_names]
        return []

    try:
        shutil.copytree(
            src, dst, symlinks=True, copy_function=shutil.copy2, ignore=ignore
        )
        for old, new in session_ids.items():
            kept = session_dir(dest, old)
            if kept.exists():
                kept.rename(session_dir(dest, new))
        write_project_identity(dest)
    except BaseException:
        shutil.rmtree(dst, ignore_errors=True)
        raise
