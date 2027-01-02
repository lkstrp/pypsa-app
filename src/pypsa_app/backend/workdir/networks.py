"""Records and the sources they convert from, as the workdir holds them."""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import stat
import uuid
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from pypsa_app.backend.errors import ForbiddenError, NotFoundError
from pypsa_app.backend.workdir.paths import (
    UPLOADS_DIR,
    app_dir,
    exclude_app_dir,
    is_checkout,
    project_dir,
)
from pypsa_app.backend.workdir.record import (
    RECORD_SUFFIX,
    SUPPORTED_SOURCE_SUFFIXES,
    ConversionStamp,
    is_record_dir,
    read_stamp,
    record_version,
)
from pypsa_app.backend.workdir.tree import (
    dangling_tier_link,
    is_lazy_link,
    resolve_visible,
    tier_blob_digest,
    visible_stat,
)
from runner.plugin.pypsa_app_snapshot import NOT_THERE, load_state, open_parent

if TYPE_CHECKING:
    from pypsa_app.backend.models import Project

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ScannedRecord:
    """A record directory found in the workdir, with its stamp if the app wrote one."""

    path: str
    stamp: ConversionStamp | None
    version: str


@dataclass(frozen=True)
class ScannedSource:
    """A network-suffixed file, its stat when seen and the record it converts to."""

    path: str
    size: int
    mtime_ns: int
    record: str
    # Set for a link into the disk store, fetched or not.
    digest: str | None = None


@dataclass(frozen=True)
class NetworkScan:
    """Every record in one workdir by path, and every candidate source by rank.

    Sources are in `SUPPORTED_SOURCE_SUFFIXES` order, then path.
    """

    records: list[ScannedRecord]
    sources: list[ScannedSource]


_STAGING_DIR = "staging"


def record_rel_for(source_rel: str) -> str:
    """Return the record path a source file converts to.

    Its suffix is swapped for `.record`.
    """
    return PurePosixPath(source_rel).with_suffix(RECORD_SUFFIX).as_posix()


def _scan_dir(
    directory: Path, prefix: str, scan: tuple[list[ScannedRecord], list[str]]
) -> None:
    records, candidates = scan
    try:
        with os.scandir(directory) as entries:
            children = list(entries)
    except OSError:
        return
    for child in children:
        if child.name.startswith("."):
            continue
        rel = f"{prefix}{child.name}"
        try:
            if child.is_dir(follow_symlinks=False):
                path = Path(child.path)
                if is_record_dir(path):
                    records.append(
                        ScannedRecord(rel, read_stamp(path), record_version(path))
                    )
                else:
                    _scan_dir(path, f"{rel}/", scan)
            elif Path(child.name).suffix.lower() in SUPPORTED_SOURCE_SUFFIXES and (
                child.is_file() or dangling_tier_link(Path(child.path))
            ):
                candidates.append(rel)
        except OSError:
            # A live run can remove an entry between the scandir and the stat.
            continue


def _source_stat(project: Project, rel: str, target: Path) -> tuple[int, int]:
    """`visible_stat`, falling back to the walk row of a lazy link ahead of it.

    The materializer places a new link before saving its walk row. Dropping that
    path from the scan would read it as removed and sweep its verdict and record.
    """
    try:
        return visible_stat(project, rel, target)
    except FileNotFoundError:
        if not is_lazy_link(target):
            raise
        entry = load_state(project_dir(project))[1].get(rel)
        if entry is None:
            raise
        return entry[1], entry[2]


def scan_networks(project: Project) -> NetworkScan:
    """Walk the workdir for records and for files that could convert into one.

    A file symlink counts only when `resolve_visible` lets it through.
    """
    root = project_dir(project)
    records: list[ScannedRecord] = []
    candidates: list[str] = []
    if root.is_dir():
        _scan_dir(root, "", (records, candidates))
    stats: dict[str, tuple[int, int]] = {}
    digests: dict[str, str | None] = {}
    for rel in candidates:
        try:
            target = resolve_visible(project, rel, must_exist=True, fetch=False)
            stats[rel] = _source_stat(project, rel, target)
            digests[rel] = tier_blob_digest(target)
        except (NotFoundError, ForbiddenError, OSError):
            continue
    ranked = sorted(
        stats,
        key=lambda rel: (
            SUPPORTED_SOURCE_SUFFIXES.index(Path(rel).suffix.lower()),
            rel,
        ),
    )
    sources = [
        ScannedSource(
            rel, stats[rel][0], stats[rel][1], record_rel_for(rel), digests[rel]
        )
        for rel in ranked
    ]
    records.sort(key=lambda record: record.path)
    return NetworkScan(records, sources)


def network_record_dir(project: Project, rel: str) -> Path:
    """Return the record directory at project path `rel`, or `NotFoundError`."""
    try:
        path = resolve_visible(project, rel, must_exist=True, fetch=False)
    except (NotFoundError, ForbiddenError, OSError) as exc:
        msg = "Network not found"
        raise NotFoundError(msg) from exc
    if not path.is_dir() or not is_record_dir(path):
        msg = "Network not found"
        raise NotFoundError(msg)
    return path


def path_in_project(project: Project, resolved: Path) -> tuple[Path, str] | None:
    """Return `open_parent`'s arguments for `resolved`, None unless below the root."""
    root = project_dir(project).resolve()
    if resolved == root or not resolved.is_relative_to(root):
        return None
    return root, resolved.relative_to(root).as_posix()


def delete_network_record(project: Project, rel: str) -> None:
    """Remove the record directory at project path `rel`, or `NotFoundError`.

    Renamed aside first, so of two concurrent deletes one reads 404 instead of failing
    mid-rmtree.
    """
    msg = "Network not found"
    at = path_in_project(project, network_record_dir(project, rel))
    if at is None:
        raise NotFoundError(msg)
    suffix = f".deleting-{uuid.uuid4().hex}"
    try:
        with open_parent(*at) as (folder, name):
            aside = f".{name}{suffix}"
            os.rename(name, aside, src_dir_fd=folder, dst_dir_fd=folder)
            mode = os.stat(aside, dir_fd=folder, follow_symlinks=False).st_mode
            # A link swapped in since the check goes, what it points to stays.
            if stat.S_ISDIR(mode):
                shutil.rmtree(aside, dir_fd=folder)
            else:
                os.unlink(aside, dir_fd=folder)
    except OSError as exc:
        if exc.errno not in NOT_THERE:
            raise
        raise NotFoundError(msg) from exc


def conversion_staging_root(project: Project) -> Path:
    """Where a conversion builds its record before publishing it. Pure path math."""
    return app_dir(project) / _STAGING_DIR


def record_dest(project: Project, source_rel: str) -> Path:
    """Where the record for source `source_rel` is published. Pure path math."""
    return resolve_visible(project, record_rel_for(source_rel), must_exist=False)


def source_present(project: Project, source_rel: str) -> bool:
    """Whether the source file a stamp names is still on disk inside the project.

    The stamp is guest-written, so a path the project does not show is not present.
    A link into the store not fetched yet counts, any other broken link does not.
    """
    rel = PurePosixPath(source_rel)
    if rel.is_absolute() or any(part.startswith(".") for part in rel.parts):
        return False
    try:
        parent = resolve_visible(
            project, rel.parent.as_posix(), must_exist=False, fetch=False
        )
        # A folder link into the store passes `resolve_visible`, the project ends here.
        if not parent.is_relative_to(project_dir(project).resolve()):
            return False
        if not rel.name:
            return False
        resolve_visible(project, source_rel, must_exist=True, fetch=False)
    except (NotFoundError, ForbiddenError, OSError, ValueError):
        return False
    return True


def discard_record(project: Project, source_rel: str) -> None:
    """Remove the record converted from `source_rel`, if there is one."""
    at = path_in_project(project, record_dest(project, source_rel))
    if at is None:
        return
    with contextlib.suppress(OSError), open_parent(*at) as (folder, name):
        shutil.rmtree(name, dir_fd=folder, ignore_errors=True)


def discard_orphan_record(project: Project, record_rel: str) -> None:
    """Remove the record at `record_rel` as a delete does.

    It is kept if its source has reappeared.
    """
    try:
        stamp = read_stamp(network_record_dir(project, record_rel))
        if (
            stamp is not None
            and stamp.source_path
            and source_present(project, stamp.source_path)
        ):
            return
        delete_network_record(project, record_rel)
    except NotFoundError:
        return
    except OSError:
        logger.warning(
            "Orphan record could not be removed",
            extra={"project_id": str(project.id), "record_path": record_rel},
            exc_info=True,
        )


def exclude_records(project: Project) -> None:
    """Keep converted records out of the checkout's git status, once it is one.

    Keyed on `is_checkout`, since an exclude written into a VM's empty `.git` would
    wedge the fill.
    """
    root = project_dir(project)
    registered = project.path is not None
    if is_checkout(root, follow_gitfile=registered):
        exclude_app_dir(root, best_effort=True, follow_gitfile=registered)


def upload_listing_rel(filename: str) -> str:
    """Return the workdir path a file named `filename` has in the uploads folder."""
    return f"{UPLOADS_DIR}/{filename}"
