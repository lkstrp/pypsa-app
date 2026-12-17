"""Uploads: the staging of a received file and its placement beside its record."""

from __future__ import annotations

import contextlib
import itertools
import os
import re
import shutil
import time
import uuid
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.workdir.networks import delete_network_record
from pypsa_app.backend.workdir.paths import UPLOADS_DIR, app_dir, project_dir
from pypsa_app.backend.workdir.record import RECORD_SUFFIX, SUPPORTED_SOURCE_SUFFIXES
from pypsa_app.backend.workdir.tree import resolve_visible

if TYPE_CHECKING:
    from pypsa_app.backend.models import Project

_STAGED_UPLOADS_DIR = "uploads"
_URL_MARKER = ".url"
_PARTIAL_PREFIX = ".part-"
# A partial file written this recently is still being received.
_RECEIVING_GRACE_SECONDS = 3600


@dataclass(frozen=True)
class StagedUpload:
    """An upload received and waiting for its conversion task to finish."""

    upload_id: str
    filename: str
    staged_at: float
    url: str | None = None


# Room kept under the 255-byte name limit for `-N.record`.
_MAX_INGEST_NAME_BYTES = 200


def check_ingest_name(filename: str) -> str:
    """Return the base name of `filename`.

    Raises `UnprocessableError` for a NUL, a dot prefix or one too long for
    `-N.record`.
    """
    name = PurePosixPath(filename).name
    if "\x00" in name:
        msg = "File name must not contain a NUL character"
        raise UnprocessableError(msg)
    if name.startswith("."):
        msg = "File name must not start with a dot"
        raise UnprocessableError(msg)
    if len(name.encode("utf-8", errors="surrogateescape")) > _MAX_INGEST_NAME_BYTES:
        msg = f"File name must be at most {_MAX_INGEST_NAME_BYTES} bytes"
        raise UnprocessableError(msg)
    return name


def _source_stems(directory: Path) -> set[str]:
    """Return case-folded stems of the source files in `directory`.

    So a case-insensitive filesystem cannot reuse a name.
    """
    try:
        names = os.listdir(directory)  # noqa: PTH208 - names only
    except OSError:
        return set()
    return {
        Path(n).stem.casefold()
        for n in names
        if Path(n).suffix.lower() in SUPPORTED_SOURCE_SUFFIXES
    }


def upload_record_rel(project: Project, filename: str) -> str:
    """Return the first free `networks/<stem>.record`.

    Then `<stem>-2.record`, and so on.

    A name is taken by an existing path or by a source file next to it that
    converts to the same record.
    """
    stem = PurePosixPath(filename).stem
    root = project_dir(project)
    sources = _source_stems(root / UPLOADS_DIR)
    for index in itertools.count(1):
        name = stem if index == 1 else f"{stem}-{index}"
        rel = f"{UPLOADS_DIR}/{name}{RECORD_SUFFIX}"
        if name.casefold() not in sources and not os.path.lexists(root / rel):
            return rel
    raise AssertionError  # pragma: no cover - the count is unbounded


def upload_record_dest(project: Project, rel: str) -> Path:
    """Where the upload record `rel` (from `upload_record_rel`) is published."""
    return resolve_visible(project, rel, must_exist=False)


def upload_source_rel(record_rel: str, filename: str) -> str:
    """Return the source path kept beside upload record `record_rel`.

    It is in its file's suffix.
    """
    return (
        PurePosixPath(record_rel).with_suffix(PurePosixPath(filename).suffix).as_posix()
    )


def place_upload_source(
    project: Project, source: Path, source_rel: str, *, link: bool
) -> Path:
    """Put `source` beside its record under a hidden name.

    It hardlinks only when `link`, else copies.
    """
    final = resolve_visible(project, source_rel, must_exist=False)
    final.parent.mkdir(parents=True, exist_ok=True)
    dest = final.with_name(f".{uuid.uuid4().hex[:12]}-{final.name}")
    if link:
        try:
            os.link(source, dest)
        except OSError:
            pass
        else:
            return dest
    try:
        shutil.copy2(source, dest)
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
    return dest


def publish_upload_source(
    project: Project, placed: Path, source_rel: str, record_rel: str
) -> None:
    """Move the file `place_upload_source` returned to `source_rel`.

    It never overwrites one that appeared meanwhile.

    On failure `placed` and the record at `record_rel` are discarded, since a record
    without its source is an orphan.
    """
    final = resolve_visible(project, source_rel, must_exist=False)
    try:
        os.link(placed, final)
    except BaseException:
        placed.unlink(missing_ok=True)
        with contextlib.suppress(NotFoundError):
            delete_network_record(project, record_rel)
        raise
    placed.unlink(missing_ok=True)


def remove_source(project: Project, source_rel: str) -> None:
    """Delete the source file at `source_rel`, tolerating one already gone."""
    resolve_visible(project, source_rel, must_exist=False).unlink(missing_ok=True)


def _staged_dir(project: Project, upload_id: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{32}", upload_id):
        msg = "Network not found"
        raise NotFoundError(msg)
    return app_dir(project) / _STAGED_UPLOADS_DIR / upload_id


def stage_upload(
    project: Project, filename: str, *, url: str | None = None
) -> tuple[str, Path]:
    """Make a staging dir for an incoming file and return its id and file path.

    Without a `url` the caller streams into `partial_upload_path(path)` and publishes
    with `finish_staged_upload`, so a scan never sees a half-written file.
    """
    name = PurePosixPath(filename).name
    upload_id = uuid.uuid4().hex
    directory = _staged_dir(project, upload_id)
    directory.mkdir(parents=True)
    path = directory / name
    if url is not None:
        (directory / _URL_MARKER).write_text(url, encoding="utf-8")
        path.touch()
    else:
        partial_upload_path(path).touch()
    return upload_id, path


def partial_upload_path(path: Path) -> Path:
    """Return the hidden name a file is streamed into.

    It is used before the file is published as `path`.
    """
    return path.with_name(f"{_PARTIAL_PREFIX}{path.name}")


def finish_staged_upload(path: Path) -> None:
    """Publish the streamed partial file under its final name."""
    os.replace(partial_upload_path(path), path)  # noqa: PTH105


def _staged_file(directory: Path) -> Path | None:
    """Return the one regular file of a staging dir, markers aside.

    The result is None when it holds none.
    """
    try:
        return next(
            (
                child
                for child in directory.iterdir()
                if child.is_file() and not child.name.startswith(".")
            ),
            None,
        )
    except FileNotFoundError:
        return None


def staged_upload_path(project: Project, upload_id: str) -> Path:
    """Return the staged file of upload `upload_id`, or `NotFoundError`."""
    path = _staged_file(_staged_dir(project, upload_id))
    if path is None:
        msg = "Network not found"
        raise NotFoundError(msg)
    return path


def list_staged_uploads(project: Project) -> list[StagedUpload]:
    """Every upload staged on the project, in id order (random, not age order)."""
    root = app_dir(project) / _STAGED_UPLOADS_DIR
    if not root.is_dir():
        return []
    found: list[StagedUpload] = []
    for directory in sorted(root.iterdir()):
        path = _staged_file(directory)
        if path is None:
            continue
        try:
            staged_at = path.stat().st_mtime
        except FileNotFoundError:
            continue
        found.append(
            StagedUpload(directory.name, path.name, staged_at, _staged_url(directory))
        )
    return found


def _staged_url(directory: Path) -> str | None:
    try:
        return (directory / _URL_MARKER).read_text(encoding="utf-8") or None
    except FileNotFoundError:
        return None


def is_receiving_upload(project: Project, upload_id: str) -> bool:
    """Whether upload `upload_id` still has a recently written partial file."""
    return _is_receiving(_staged_dir(project, upload_id))


def _is_receiving(directory: Path) -> bool:
    """Whether the dir holds a partial file written within the grace period."""
    try:
        children = list(directory.iterdir())
    except FileNotFoundError:
        return False
    for child in children:
        if not child.name.startswith(_PARTIAL_PREFIX):
            continue
        try:
            age = time.time() - child.stat().st_mtime
        except FileNotFoundError:
            continue  # published meanwhile
        if age < _RECEIVING_GRACE_SECONDS:
            return True
    return False


def list_staging_ids(project: Project) -> list[str]:
    """Return the id of every staging dir of the project.

    Those still receiving are excluded.
    """
    root = app_dir(project) / _STAGED_UPLOADS_DIR
    if not root.is_dir():
        return []
    return sorted(
        child.name
        for child in root.iterdir()
        if child.is_dir() and not _is_receiving(child)
    )


def drop_staged_upload(project: Project, upload_id: str) -> None:
    """Remove an upload's staging, tolerating one already gone."""
    shutil.rmtree(_staged_dir(project, upload_id), ignore_errors=True)
