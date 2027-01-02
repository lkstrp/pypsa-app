"""Copy a project for a session fork: database rows, then the working directory."""

from __future__ import annotations

import logging
import re
import shutil
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import (
    BoardEntry,
    Document,
    DocumentVersion,
    NetworkSourceVerdict,
)
from pypsa_app.backend.services.projects.history import refuse_half_rebuilt
from pypsa_app.backend.services.projects.project import add_fork_project
from pypsa_app.backend.workdir import history
from pypsa_app.backend.workdir.copy import copy_tree
from pypsa_app.backend.workdir.git import clone_worktree
from pypsa_app.backend.workdir.paths import (
    is_checkout,
    project_dir,
    session_dir,
    sessions_dir,
    write_project_identity,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Mapping

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, User


logger = logging.getLogger(__name__)


class IdMap:
    """Old to new UUID strings, applied to ids embedded in copied JSON and text."""

    def __init__(self) -> None:
        self._map: dict[str, str] = {}
        self._pattern: re.Pattern[str] | None = None

    def add(self, old: uuid.UUID | str, new: uuid.UUID | str) -> None:
        self._map[str(old)] = str(new)
        self._pattern = None

    def get(self, old: uuid.UUID | str) -> str | None:
        return self._map.get(str(old))

    def remap(self, value: Any) -> Any:
        """``value`` with every known old id inside its strings replaced.

        Walks dict values, lists and strings.
        """
        if not self._map:
            return value
        if self._pattern is None:
            self._pattern = re.compile("|".join(map(re.escape, self._map)))
        return self._walk(value, self._pattern)

    def _walk(self, value: Any, pattern: re.Pattern[str]) -> Any:
        if isinstance(value, str):
            return pattern.sub(lambda m: self._map[m.group(0)], value)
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
    keep_unlisted: Mapping[uuid.UUID, Collection[int]] = {},
) -> tuple[Project, IdMap]:
    """Copy ``source``'s rows into a new provisioned project owned by ``owner``.

    Flushes without committing. Listed documents come across with every version, an
    unlisted one only with the versions `keep_unlisted` names, under their numbers.
    Ids inside bodies are remapped, while author, time and message are kept as they
    are.
    """
    id_map = id_map if id_map is not None else IdMap()
    project = add_fork_project(db, source, owner)
    id_map.add(source.id, project.id)

    # One statement, so a document deleted meanwhile is not copied without versions.
    stored = db.execute(
        select(Document, DocumentVersion)
        .join(DocumentVersion, DocumentVersion.document_id == Document.id)
        .where(
            Document.project_id == source.id,
            Document.listed | Document.id.in_(list(keep_unlisted)),
        )
    ).all()
    kept = [
        (document, version)
        for document, version in stored
        if document.listed or version.number in keep_unlisted[document.id]
    ]
    documents = list(dict.fromkeys(document for document, _ in kept))
    entries = db.scalars(
        select(BoardEntry).where(BoardEntry.project_id == source.id)
    ).all()
    for row_id in (
        *(d.id for d in documents),
        *(e.id for e in entries),
    ):
        id_map.add(row_id, uuid.uuid4())

    for document in documents:
        db.add(
            Document(
                id=_as_uuid(id_map.get(document.id)),
                project_id=project.id,
                kind=document.kind,
                name=document.name,
                slug=document.slug,
                listed=document.listed,
                kept=document.kept,
                renamed_at=document.renamed_at,
                created_at=document.created_at,
            )
        )
    db.flush()
    for _, version in kept:
        db.add(
            DocumentVersion(
                document_id=_as_uuid(id_map.get(version.document_id)),
                number=version.number,
                body=id_map.remap(version.body),
                author_id=version.author_id,
                by_assistant=version.by_assistant,
                message_id=version.message_id,
                autosave=version.autosave,
                created_at=version.created_at,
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
                document_id=_as_uuid(id_map.get(entry.document_id))
                if entry.document_id
                else None,
                flipped=entry.flipped,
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


def _copy_checkout(
    src: Path,
    dst: Path,
    ignore: Callable[[str, list[str]], list[str]],
    *,
    ref: str | None,
) -> None:
    """Copy a working directory, git objects last so no ref lacks its object.

    No write to the copy may reach the source, so a `.git` file is never copied. The
    guest writes an app-owned directory, so its `.git` counts only as a real folder
    and no link in it is kept.
    """
    git_dir, objects = src / ".git", src / ".git" / "objects"
    # Only a registered folder has a `ref`, and its links are the user's own.
    app_owned = ref is None

    def ignore_git(directory: str, names: list[str]) -> list[str]:
        # A lock belongs to a command in the source and would block the copy.
        skipped = [n for n in names if n.endswith(".lock")]
        if Path(directory) == git_dir:
            skipped.append("objects")
        return skipped

    linked = git_dir.is_file()
    repository = git_dir.is_dir() and not (app_owned and git_dir.is_symlink())

    def ignore_tree(directory: str, names: list[str]) -> list[str]:
        skipped = ignore(directory, names)
        here = Path(directory)
        # A nested `.git` file points into the source's repository, which a clone lacks.
        nested = linked and ".git" in names and (here / ".git").is_file()
        if nested or (here == src and (app_owned or linked or git_dir.is_dir())):
            skipped.append(".git")
        return skipped

    def copy_git(below: str) -> None:
        if app_owned:
            copy_tree(src, dst / below, below=below, ignore=ignore_git, links="drop")
        else:
            shutil.copytree(
                src / below,
                dst / below,
                copy_function=shutil.copy2,
                ignore=ignore_git,
                ignore_dangling_symlinks=True,
                dirs_exist_ok=True,
            )

    dst.mkdir(parents=True)
    if linked and is_checkout(src, follow_gitfile=not app_owned):
        clone_worktree(src, dst, ref)
    elif repository:
        copy_git(".git")
    copy_tree(src, dst, ignore=ignore_tree, links="keep")
    if repository and objects.is_dir():
        copy_git(".git/objects")


def copy_project_files(
    source: Project, dest: Project, *, session_ids: dict[uuid.UUID, uuid.UUID]
) -> None:
    """Copy ``source``'s working directory into ``dest``'s and stamp its identity.

    Of the app-owned session dirs only those in ``session_ids`` come across, renamed
    to the new session id. A failed copy removes the partial destination. Raises
    `UnavailableError` for a source that is only half rebuilt.
    """
    refuse_half_rebuilt(source)
    src, dst = project_dir(source), project_dir(dest)
    source_sessions = sessions_dir(source)
    kept_names = {str(old) for old in session_ids}

    def ignore(directory: str, names: list[str]) -> list[str]:
        if Path(directory) == source_sessions:
            return [n for n in names if n not in kept_names]
        return []

    try:
        _copy_checkout(src, dst, ignore, ref=history.history_ref(source))
        for old, new in session_ids.items():
            kept = session_dir(dest, old)
            if kept.exists():
                kept.rename(session_dir(dest, new))
        write_project_identity(dest)
        if is_checkout(dst, follow_gitfile=dest.path is not None):
            history.adopt_copy(dest, source)
    except BaseException as exc:
        if isinstance(exc, UnprocessableError):
            # The cause holds git's own words, which the client does not get.
            logger.warning(
                "The working directory was not copied",
                exc_info=True,
                extra={"project_id": str(source.id)},
            )
        shutil.rmtree(dst, ignore_errors=True)
        raise
